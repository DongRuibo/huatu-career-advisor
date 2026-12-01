// AudioContext 将麦克风输入重采样到 16 kHz，这里把单声道样本编码成 100 毫秒 PCM16 帧。
class SpeechCapture extends AudioWorkletProcessor {
  constructor() {
    super()
    this.frame = new DataView(new ArrayBuffer(3200))
    this.offset = 0
    this.capturing = true
    this.port.onmessage = () => {
      this.capturing = false
      if (this.offset) this.sendFrame()
      this.port.postMessage('flushed')
    }
  }

  sendFrame() {
    const audio = this.frame.buffer.slice(0, this.offset)
    this.port.postMessage(audio, [audio])
    this.offset = 0
  }

  process(inputs) {
    const samples = inputs[0]?.[0]
    if (!this.capturing || !samples) return true
    for (const sample of samples) {
      const value = Math.max(-1, Math.min(1, sample))
      this.frame.setInt16(this.offset, value * (value < 0 ? 32768 : 32767), true)
      this.offset += 2
      if (this.offset === this.frame.byteLength) this.sendFrame()
    }
    return true
  }
}

registerProcessor('speech-capture', SpeechCapture)
