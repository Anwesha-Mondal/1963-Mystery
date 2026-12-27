# The Glass Widow of Darjeeling

**Twilio Voice AI Hackathon · Track 2**

A dead 1963 Calcutta–Darjeeling trunk line rings through to Kanchankothi in a monsoon blackout. Meera has five tapes and needs a caller to make sense of them. The caller listens, links evidence, and confirms an accusation. The Sound Evidence Board follows the call and shows the resulting SMS dispatches.

### Run the demo without a phone

Requires Python 3.11+ and the dependencies in [requirements.txt](requirements.txt). The MP3s are included.

~~~bash
python -m venv .venv
# Windows PowerShell
.\.venv\Scripts\Activate.ps1
# macOS or Linux
source .venv/bin/activate

python -m pip install -r requirements.txt
python -m pytest -q
python simulator.py --keep-open
~~~

The simulator starts Uvicorn on loopback, signs its Conversation Relay handshake, plays the scripted Ending A path, verifies the MP3 responses, and checks the board and both simulated SMS entries. Open [the local evidence board](http://127.0.0.1:8765/dashboard) after it prints the address. Remove `--keep-open` for a quick verification that exits on its own. Add `--listen` to hear the MP3s with FFplay installed. Add `--live-model` to exercise OpenAI with the key from `.env`. The simulator keeps Twilio voice and SMS local in both modes.

On Windows, if script activation is restricted, run commands through `.\.venv\Scripts\python.exe`.

### Run on a Twilio phone number

1. Copy `.env.example` to `.env`. Set the OpenAI key, Twilio account SID, account auth token, and the Twilio phone number in E.164 format. Use a Voice- and SMS-capable number on the same Twilio account or subaccount. Keep one Uvicorn worker for this demo, since call state and SMS deduplication live in memory.
2. Install ngrok, connect its agent to your account, and run `ngrok http 8000`. Set `HOST` to the exact public HTTPS origin shown by ngrok. Include neither a path nor a query. [ngrok quickstart](https://ngrok.com/docs/start)
3. Start the app in another terminal with `python -m uvicorn app:app --host 127.0.0.1 --port 8000`. If the tunnel hostname changes, update `HOST` and restart the app.
4. In Twilio Console, open **Communications → Voice → Settings → Privacy & Security**. Read and accept the **Predictive and Generative AI/ML Features Addendum** for Conversation Relay and save. In Legacy Console, find the addendum under **Voice → Settings → General**. [Conversation Relay onboarding](https://www.twilio.com/docs/voice/conversationrelay/onboarding)
5. Under **Builder tools → TwiML host & config → TwiML apps**, create a TwiML App. Set its Voice URL to `https://YOUR_NGROK_HOST/twiml` with method **POST**. On the Voice-capable phone number, configure **A call comes in** to use that TwiML App. Save the number settings. [Voice onboarding](https://www.twilio.com/docs/voice/conversationrelay/onboarding)
6. Open [the local evidence board](http://127.0.0.1:8000/dashboard), or open `/dashboard` on the public origin, then dial the Twilio number. For a trial account, check the trial call/SMS restrictions and use a verified test handset where required. For real text delivery, the sender must be eligible for SMS to the recipient’s country. [Twilio trial information](https://www.twilio.com/docs/usage/tutorials/how-to-use-your-free-trial-account) · [Twilio Message resource](https://www.twilio.com/docs/messaging/api/message-resource)

The webhook chooses Google `en-IN-Neural2-A` for Meera. Conversation Relay performs transcription, synthesis, and barge-in audio control. The webhooks and voice WebSocket require Twilio’s signature. SMS delivery callbacks are set on each outbound message and update the board asynchronously. [Voice selection](https://www.twilio.com/docs/voice/conversationrelay/voice-configuration) · [Relay WebSocket messages](https://www.twilio.com/docs/voice/conversationrelay/websocket-messages) · [Signed webhooks](https://www.twilio.com/docs/usage/webhooks/webhooks-security) · [SMS delivery callbacks](https://www.twilio.com/docs/messaging/guides/outbound-message-status-in-status-callbacks)

The OpenAI API still lists `gpt-4o-mini` with streaming and function calling. Its scheduled shutdown is January 14, 2027. The app keeps it as the requested default. To use the documented replacement with this integration, set `OPENAI_MODEL=gpt-6-luna` and restart. [GPT-4o mini](https://developers.openai.com/api/docs/models/gpt-4o-mini) · [API deprecations](https://developers.openai.com/api/docs/deprecations) · [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna)

Set `DEMO_MODE=true` for extra game event logging and **Reset board**. The button clears the current browser’s display until another call appears. Start a fresh call to get a new game.

### Three-minute demo

Wait for Meera’s reply after each utterance. For the numbered tapes, you can also use the phone keypad.

| Approx. | Say | Listen for or watch |
| --- | --- | --- |
| 0:00 | “Play tape two.” | Rohan, porcelain, and the hollow knock |
| 0:22 | “Play tape four.” | Missing clock tick, lighter, and whisper |
| 0:44 | “The knock matches the whisper.” | The 2–4 edge lights up and Rohan’s message appears |
| 0:58 | “Play tape five.” | Devraj says Meera’s name |
| 1:12 | “Devraj knew all along.” | Tape 5 glows |
| 1:20 | “Play tape one.” | The snip and the three-note hum |
| 1:40 | “The snip matches Meera’s hum.” | Tape 1 lights up as confirmed |
| 1:50 | “Ananya is behind the glass. I trust Devraj.” | Meera asks whether this is your final answer |
| 1:57 | “Yes, that’s my final answer.” | Ending A, Tape 6, then the SMS from Meera at 83 |

To demo the bonus link on a separate call, play tapes 3 and 4 and say “The same lighter and the missing clock tick show the tape was spliced.” To demo barge-in, speak over Meera or a tape, then ask for another tape. Say “Hold the line” to hear the latest tape once with its cues boosted.

### Troubleshooting

| Symptom | Check |
| --- | --- |
| Call never reaches Meera | Confirm the Conversation Relay addendum was accepted, the number uses the right TwiML App, the method is POST, and ngrok is online. Check the Twilio Debugger and the Uvicorn console. |
| HTTP 403 or a WebSocket handshake fails | Use the account auth token for the number’s account or subaccount. Check the exact public `HOST` and URL configured in Console. Unsigned calls to the Twilio routes return 403. |
| Meera says the line is breaking up | Check the OpenAI key, project permissions, billing, and model access. Run `python simulator.py --live-model` to exercise the model independently of the phone or carrier. |
| Tape is silent or a play error appears | Fetch `https://YOUR_NGROK_HOST/audio/tape-2.mp3` and confirm you receive an MP3. Check Relay error codes and the tunnel’s response. Boost clue playback with “Hold the line.” |
| Board reports reconnecting | Open the board from the tunnel origin or from loopback. If ngrok shows a browser warning, click **Visit Site**, then reload the page. [ngrok browser warning](https://ngrok.com/docs/faq/browser-warning) |
| SMS is unavailable or failed | Check the sender, verified destination, messaging permissions and account restrictions. In Twilio’s Messaging logs, look for a matching request and its status or error code. Blocked caller ID cannot receive a clue SMS. |
| SMS stays at sent | Check the signed status callback request in Twilio. Carrier delivery receipts may arrive later. The display distinguishes `sent` from `delivered`. [Outbound message states](https://www.twilio.com/docs/messaging/guides/outbound-message-status-in-status-callbacks) |

### Project layout

| File | Responsibility |
| --- | --- |
| `engine.py` and `case.json` | Facts, budgets, evidence gates, moods, final-answer confirmation, endings, scripted lines and SMS text |
| `app.py` | FastAPI entry point, signed TwiML and WebSocket transport, call tasks and evidence board updates |
| `llm.py` | One streamed OpenAI Chat Completions request per caller turn, with native function calls and an unlocked-evidence prompt. [OpenAI function calling](https://developers.openai.com/api/docs/guides/function-calling) |
| `sms.py` | Background SMS requests and signed delivery receipt handling |
| `dashboard.html` | Live board of the five tapes, confirmed links, ending and dispatch status |
| `audio/` and [AUDIO_SCRIPT.md](AUDIO_SCRIPT.md) | Clearly labeled synthetic demo recordings and the production audio cue sheet |

Twilio supplies the caller’s number at setup. The app retains it for the live call and any already queued SMS, and the board omits numbers and transcripts. Relay provides the actual spoken prefix for interruptions. The app keeps that prefix and the tool-call/result pair if a tool already ran. When an ending is reached, the game plays its ending media. The session closes after the measured clip duration plus an allowance for the intro line and media fetch. Ending C’s recording folds back to Meera waking in bed.
