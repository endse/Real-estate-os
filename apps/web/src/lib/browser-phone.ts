/**
 * The CRM as a phone: the computer's microphone is the caller. It speaks the same messages as
 * services/backend/app/static/dev_talk.html. The token goes in the start message, never a URL.
 */
import { ApiError, errorMessage } from "./api";

export interface BrowserCall {
  url: string;
  token: string;
  expires_at: string;
}

export interface PhoneHandlers {
  /** Asked for only once the microphone is granted: the token lasts 60 seconds. */
  getToken: () => Promise<BrowserCall>;
  onConnecting: () => void;
  onLive: () => void;
  /** 0 to 1. */
  onLevel: (level: number) => void;
  onCallId: (id: string) => void;
  /** Once, however the call ends. Not called after hangUp(). */
  onEnd: (error: string) => void;
}

export const MESSAGES = {
  insecure:
    "This page is not secure, so the browser will not give it the microphone. Open the CRM over https, or on http://localhost.",
  unsupported: "This browser cannot capture audio. Use a current Chrome, Edge, Firefox or Safari.",
  blocked:
    "Microphone access was blocked. Allow the microphone for this page in the browser, then try again.",
  missing: "No microphone was found. Connect one, then try again.",
  refused: "The server refused this call. Please try again.",
  limit: "The daily limit for calls from the CRM has been reached. Try again tomorrow.",
  lost: "The connection was lost, so the call ended.",
  unreachable: "Could not connect to the voice server. Check that it is running, then try again.",
};

const NORMAL_REASONS = ["agent_ended", "caller_hangup", "max_duration"];

function audioProblem(error: unknown): string {
  const name = error instanceof Error ? error.name : "";
  if (name === "NotAllowedError" || name === "SecurityError") return MESSAGES.blocked;
  if (name === "NotFoundError" || name === "OverconstrainedError") return MESSAGES.missing;
  const detail = error instanceof Error ? error.message : "";
  return `Could not start audio. Check that no other program is using the microphone. ${detail}`.trim();
}

function toBase64(buffer: ArrayBuffer): string {
  return btoa(String.fromCharCode(...new Uint8Array(buffer)));
}

function fromBase64(text: string): Float32Array {
  const bytes = Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
  const view = new DataView(bytes.buffer);
  return Float32Array.from(
    { length: bytes.length >> 1 },
    (_, i) => view.getInt16(2 * i, true) / 32768,
  );
}

/** Starts a call. hangUp() ends it and frees everything, also while it is still starting. */
export function startPhone(on: PhoneHandlers): { hangUp: () => void } {
  let over = false;
  let context: AudioContext | null = null;
  let stream: MediaStream | null = null;
  let socket: WebSocket | null = null;
  let stop = () => {};

  const stopTracks = () => stream?.getTracks().forEach((track) => track.stop());

  function release() {
    over = true;
    if (socket && socket.readyState <= WebSocket.OPEN) socket.close();
    stopTracks();
    if (context && context.state !== "closed") void context.close().catch(() => undefined);
  }

  function end(error: string) {
    if (over) return;
    release();
    on.onEnd(error);
  }

  async function run() {
    if (!window.isSecureContext) return end(MESSAGES.insecure);
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
      return end(MESSAGES.unsupported);
    }
    try {
      // Made while the click that started the call still counts as a user gesture.
      context = new AudioContext();
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
      });
      // Hung up while the browser was still asking.
      if (over) return stopTracks();
      await context.audioWorklet.addModule("/phone-worklets.js");
      await context.resume();
    } catch (error) {
      return end(audioProblem(error));
    }
    if (over) return;
    stream.getTracks().forEach((track) => (track.onended = () => end(MESSAGES.missing)));
    on.onConnecting();

    let call: BrowserCall;
    try {
      call = await on.getToken();
    } catch (error) {
      const limited = error instanceof ApiError && error.code === "rate_limited";
      return end(limited ? MESSAGES.limit : errorMessage(error));
    }
    if (over) return;
    try {
      connect(call, context, stream);
    } catch {
      end(MESSAGES.unreachable);
    }
  }

  function connect(call: BrowserCall, audio: AudioContext, microphone: MediaStream) {
    const sid = `MZweb${Date.now()}`;
    let sequence = 1;
    let chunk = 0;
    let opened = false;
    const ws = (socket = new WebSocket(call.url));
    const send = (message: object) => {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(message));
    };
    const playback = new AudioWorkletNode(audio, "playback", { outputChannelCount: [1] });
    playback.connect(audio.destination);
    playback.port.onmessage = ({ data }) =>
      send({ event: "mark", stream_sid: sid, mark: { name: data.mark } });

    const capture = new AudioWorkletNode(audio, "capture", { numberOfOutputs: 0 });
    capture.port.onmessage = ({ data }) => {
      if (over) return;
      on.onLevel(Math.min(1, data.level * 5));
      chunk += 1;
      sequence += 1;
      send({
        event: "media",
        sequence_number: String(sequence),
        stream_sid: sid,
        media: {
          chunk: String(chunk),
          timestamp: String((chunk - 1) * 20),
          payload: toBase64(data.pcm),
        },
      });
    };
    stop = () =>
      send({
        event: "stop",
        stream_sid: sid,
        stop: { call_sid: `CA${sid}`, account_sid: "web", reason: "hangup" },
      });

    ws.onopen = () => {
      opened = true;
      send({ event: "connected" });
      send({
        event: "start",
        sequence_number: "1",
        stream_sid: sid,
        start: {
          stream_sid: sid,
          call_sid: `CA${sid}`,
          account_sid: "web",
          custom_parameters: { bc: call.token },
          media_format: { encoding: "base64", sample_rate: "8000", bit_rate: "128kbps" },
        },
      });
      audio.createMediaStreamSource(microphone).connect(capture);
      on.onLive();
    };
    ws.onmessage = ({ data }) => {
      if (over) return;
      try {
        const message = JSON.parse(data);
        if (message.event === "media") {
          const samples = fromBase64(message.media.payload);
          playback.port.postMessage({ type: "media", samples });
        } else if (message.event === "mark") {
          playback.port.postMessage({ type: "mark", name: message.mark.name });
        } else if (message.event === "clear") {
          playback.port.postMessage({ type: "clear" });
        } else if (message.event === "call") {
          on.onCallId(String(message.call_id));
        }
      } catch {
        // A message that cannot be read is skipped.
      }
    };
    ws.onclose = (event) => {
      if (event.reason === "call refused") return end(MESSAGES.refused);
      if (NORMAL_REASONS.includes(event.reason)) return end("");
      end(opened ? MESSAGES.lost : MESSAGES.unreachable);
    };
  }

  void run();
  return {
    hangUp() {
      if (over) return;
      stop();
      release();
    },
  };
}
