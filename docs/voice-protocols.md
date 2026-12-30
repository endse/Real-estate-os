# Voice wire formats

Copied from vendor docs on 27 Dec 2026. Items marked **UNVERIFIED** need a live session to confirm.

## Exotel AgentStream (Exotel connects to us)
JSON text frames. **Every value is a string, both ways**; a wrong type from us ends the call.
- Handshake must finish in 5 s, with no retry. Auth: `Authorization: Basic base64(user:pass)`.
- In: `{"event":"connected"}`, then
  `{"event":"start","sequence_number":"1","stream_sid":"MZ..","start":{"stream_sid","call_sid","account_sid","from"?,"to"?,"custom_parameters":{},"media_format":{"encoding":"base64","sample_rate":"8000","bit_rate":"128kbps"}}}`
- In: `{"event":"media","sequence_number","stream_sid","media":{"chunk","timestamp","payload"}}`, one 20 ms PCM16 frame each. `timestamp` jumps when packets were lost.
- In: `dtmf` `{"dtmf":{"digit","duration"}}`, `mark` (ours, echoed once all earlier audio has played), `stop` `{"stop":{"call_sid","account_sid","reason"}}`.
- Out: `{"event":"media","stream_sid","media":{"payload"}}` about 100 ms each, multiple of 320 bytes. `{"event":"mark","stream_sid","mark":{"name"}}`. `{"event":"clear","stream_sid"}` stops playback and discards queued media and marks (discarded marks are never echoed). `{"event":"stop","stream_sid"}` ends the call.
- Sending far ahead fills Exotel's buffer, and further media is dropped.

## OpenAI GPT-Live
`wss://api.openai.com/v1/live/sessions`, header `Authorization: Bearer KEY`. Full duplex.
1. Send first: `{"type":"session.start","event_id","session":{...}}` with
   `model`, `instructions`, `speech_eagerness` (low|medium|high), `store:false`,
   `audio:{"format":{"type":"audio/pcmu","rate":8000},"output":{"voice":"nira"}}` (one format for both directions; mu-law, one byte per sample),
   `input:[{"type":"message","role":"developer","content":[{"type":"input_text","text":"<greeting instruction>"}]}]`,
   `delegation:{"type":"responses","responses":{"model","instructions","tools":[{"type":"function","name","description","parameters"}],"tool_choice":"auto"}}`.
2. Wait for `session.started` before sending audio. Then stream continuously, silence included.
- Send audio: `{"type":"session.input_audio.append","audio":"<b64>"}`.
- Receive: `session.output_audio.delta` `{delta}`. No timing and no "done" event.
  `session.input_transcript.delta` / `session.output_transcript.delta` `{delta,start_ms,end_ms}`: fragments, append exactly, no end-of-turn event.
- Tools: envelope `{"type":"response.event","delegation_id","event":{...}}`. A call is a nested `response.output_item.done` whose `item` is `{"type":"function_call","call_id","name","arguments":"<json string>"}`. Nested `response.created` / `response.completed` carry `response.id`; their `output` is always empty.
  Reply to every call with `{"type":"response.item.create","event_id","item":{"type":"function_call_output","call_id","output":"<string>"}}`, then send **one** `{"type":"response.create","event_id"}`. Missing or duplicate results are rejected.
- Steer: `session.instructions.append` / `session.thinking.append` / `session.commentary.append` `{event_id,delegation_id:null,content}` (max 500 tokens).
- Errors: `{"type":"error","error":{"code","message","client_event_id"}}`. `responses_validation_failed` is not fatal.
- Close: send `session.close`, keep reading until `session.closed` `{usage,reason}`, up to 15 s.
- There is **no interruption event**. The model stops itself; we must drop queued audio. **UNVERIFIED:** whether audio arrives faster than real time, and whether silence is streamed between replies.

## Google Gemini Live (`gemini-live-1`)
`wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?key=KEY` (the key is in the URL: never log it). Turn-based with barge-in.
1. Send first: `{"setup":{"model":"models/gemini-live-1","generationConfig":{"responseModalities":["AUDIO"],"speechConfig":{"voiceConfig":{"prebuiltVoiceConfig":{"voiceName":"Kore"}},"languageCode":"hi-IN"}},"systemInstruction":{"parts":[{"text"}]},"inputAudioTranscription":{},"outputAudioTranscription":{},"realtimeInputConfig":{"automaticActivityDetection":{"silenceDurationMs":600,"prefixPaddingMs":200}},"contextWindowCompression":{"slidingWindow":{}},"tools":[{"functionDeclarations":[{"name","description","parameters"}]}]}}`. **UNVERIFIED:** `hi-IN` with this voice.
2. Wait for `setupComplete`. Then send `{"realtimeInput":{"text":"<greeting instruction>"}}` so it speaks first.
- Send audio: `{"realtimeInput":{"audio":{"data":"<b64>","mimeType":"audio/pcm;rate=16000"}}}`. Output is PCM16 24 kHz.
- Receive in `serverContent`: `modelTurn.parts[].inlineData.data`, `inputTranscription.text`, `outputTranscription.text`, `interrupted:true` (flush playback), `turnComplete`. One message can hold several of these.
- Tools: `{"toolCall":{"functionCalls":[{"id","name","args":{}}]}}`, answered with `{"toolResponse":{"functionResponses":[{"id","name","response":{"result":...}}]}}`. `toolCallCancellation` may arrive.
- End the caller's turn early: `{"realtimeInput":{"audioStreamEnd":true}}`, then keep sending audio as before. Measured with `gemini-4-live` on 30 December 2026: with `silenceDurationMs` 2000 it answered 0.7 to 1.1 s after speech instead of 2.2 s.
- Tell the model something without a spoken reply: `{"clientContent":{"turns":[{"role":"user","parts":[{"text"}]}],"turnComplete":false}}`. `realtimeInput.text` always gets a spoken reply and interrupts a running one; role `system` is refused (1007).
- `gemini-4-live` refuses `enableAffectiveDialog` ("Emotion awareness is not supported") and `thinkingBudget`. It accepts `proactivity.proactiveAudio`, `thinkingLevel` and leaving out `languageCode`; none of them made a clear difference to the delay.
- `goAway` warns of a disconnect. Messages can arrive as binary frames holding JSON.
