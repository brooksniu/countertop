// This page's microphone and speaker, for the CLIs' own voice features. Both are opened when
// someone starts to talk, and closed completely afterwards.
import { socketUrl } from './util.js';

const MICROPHONE_RATE = 16000;
const SPEAKER_RATE = 24000;

function close(line) {
  line.stream?.getTracks().forEach((track) => track.stop());
  if (line.context && line.context.state !== 'closed') line.context.close();
  line.socket?.close();
}

async function open(line, isWanted, onend) {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error('This browser only allows the microphone on a secure (https) address.');
  }
  // Every wait is followed by a look at whether it was stopped meanwhile, so nothing stays open.
  const still = () => { if (!isWanted()) throw new Error(''); };
  try {
    line.stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch (error) {
    throw new Error(error.name === 'NotFoundError' ? 'No microphone was found on this device.'
      : 'The microphone is blocked. Allow it for this page in your browser.');
  }
  still();
  line.stream.getAudioTracks()[0].addEventListener('ended', onend);
  line.context = new AudioContext();
  await line.context.audioWorklet.addModule(new URL('voice-worklet.js', import.meta.url));
  still();
  await line.context.resume();
  still();
  const microphone = new AudioWorkletNode(line.context, 'microphone', {
    numberOfOutputs: 0, processorOptions: { rate: MICROPHONE_RATE },
  });
  const speaker = new AudioWorkletNode(line.context, 'speaker', {
    numberOfInputs: 0, processorOptions: { rate: SPEAKER_RATE },
  });
  line.context.createMediaStreamSource(line.stream).connect(microphone);
  speaker.connect(line.context.destination);

  const socket = line.socket = new WebSocket(socketUrl('/ws/voice'));
  socket.binaryType = 'arraybuffer';
  let wanted = false; // sound leaves this page only while a session is recording
  microphone.port.onmessage = ({ data }) => { if (wanted && socket.readyState === 1) socket.send(data); };
  socket.onmessage = ({ data }) => {
    if (typeof data === 'string') wanted = JSON.parse(data).on;
    else speaker.port.postMessage(data, [data]);
  };
  await new Promise((resolve, reject) => {
    socket.onopen = resolve;
    socket.onclose = () => { reject(new Error('The dashboard could not take the sound.')); onend(); };
  });
  still();
}

export const voice = {
  line: null, // what is open now: the stream, its audio context and the connection
  listening: new Set(), // sessions that are recording
  speaking: new Set(),

  get on() { return this.line !== null; },

  async start() {
    if (this.on) return;
    const line = this.line = {};
    try {
      await open(line, () => this.line === line, () => { if (this.line === line) this.stop(); });
    } catch (error) {
      close(line);
      if (this.line === line) this.line = null;
      throw error;
    }
  },

  // With several pages open, the one in use is heard.
  here() { if (this.line?.socket?.readyState === 1) this.line.socket.send('here'); },

  stop() {
    const line = this.line;
    this.line = null;
    if (line) close(line);
  },
};
