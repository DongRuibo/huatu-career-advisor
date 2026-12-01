<script setup lang="ts">
import { Mic, Square } from '@lucide/vue'
import { onBeforeUnmount, ref } from 'vue'
import workletUrl from '../speech-capture.js?url&no-inline'
import type { Speaker, Utterance } from '../types'

const props = defineProps<{
  sessionId: string
  locked: boolean
  submit: (turn: Utterance) => Promise<boolean>
}>()

type Backend = 'mock' | 'sherpa'
type Caption = { segment_id: string; text: string }
type Interim = Caption & { type: 'interim'; revision: number }
type SpeechEvent = { session_id: string } & (
  | { type: 'ready'; backend: Backend }
  | Interim
  | (Caption & { type: 'final' })
  | { type: 'error'; code: string; message: string }
  | { type: 'ended' }
)
type Recording = {
  socket: WebSocket
  media?: MediaStream
  context?: AudioContext
  source?: MediaStreamAudioSourceNode
  worklet?: AudioWorkletNode
  mockTimer?: number
  stopTimer?: number
}
type Draft = { id: string; text: string; speaker: Speaker | ''; backend: Backend }

const phase = ref<'idle' | 'connecting' | 'permission' | 'listening' | 'stopping'>('idle')
const phaseLabels = { idle: '', connecting: '正在连接', permission: '正在等待麦克风', listening: '正在转写', stopping: '正在生成最终文字' }
const backend = ref<Backend>()
const interim = ref<Interim>()
const errorMessage = ref('')
const drafts = ref<Draft[]>([])
const submitting = ref(false)
const finalized = new Set<string>()
let recording: Recording | undefined

function releaseCapture(active: Recording) {
  window.clearInterval(active.mockTimer)
  window.clearTimeout(active.stopTimer)
  active.media?.getTracks().forEach((track) => track.stop())
  active.source?.disconnect()
  active.worklet?.disconnect()
  active.worklet?.port.close()
  if (active.context && active.context.state !== 'closed') void active.context.close().catch(() => {})
  active.media = active.source = active.worklet = active.context = undefined
}

function closeRecording(message = '') {
  const active = recording
  recording = undefined
  phase.value = 'idle'
  interim.value = undefined
  errorMessage.value = message
  if (!active) return
  releaseCapture(active)
  active.socket.close()
}

function sendAudio(active: Recording, audio: ArrayBuffer) {
  if (active.socket.readyState !== WebSocket.OPEN) return
  if (active.socket.bufferedAmount > 32000) {
    closeRecording('音频传输出现积压，请重新开始')
    return
  }
  active.socket.send(audio)
}

async function capture(active: Recording, mode: Backend) {
  if (mode === 'mock') {
    phase.value = 'listening'
    active.mockTimer = window.setInterval(() => sendAudio(active, new ArrayBuffer(3200)), 300)
    return
  }
  phase.value = 'permission'
  if (!navigator.mediaDevices?.getUserMedia) {
    closeRecording('需要在 localhost 或 HTTPS 页面使用麦克风')
    return
  }
  try {
    const media = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 }, video: false })
    if (recording !== active) {
      // 在权限对话框打开期间切换了会话时，释放稍后获准的麦克风。
      media.getTracks().forEach((track) => track.stop())
      return
    }
    active.media = media
    const context = active.context = new AudioContext({ sampleRate: 16000 })
    await context.audioWorklet.addModule(workletUrl)
    await context.resume()
    if (recording !== active) return
    active.source = context.createMediaStreamSource(media)
    const worklet = active.worklet = new AudioWorkletNode(context, 'speech-capture', { channelCount: 1, channelCountMode: 'explicit' })
    worklet.port.onmessage = ({ data }: MessageEvent<ArrayBuffer | 'flushed'>) => {
      if (recording !== active) return
      if (data === 'flushed') {
        releaseCapture(active)
        if (active.socket.readyState === WebSocket.OPEN) active.socket.send('stop')
      } else {
        sendAudio(active, data)
      }
    }
    worklet.onprocessorerror = () => { if (recording === active) closeRecording('麦克风音频处理失败，请重试') }
    // 节点不写入输出，连接到扬声器节点只用于驱动持续采集。
    active.source.connect(worklet).connect(context.destination)
    phase.value = 'listening'
  } catch (error) {
    if (recording !== active) return
    const name = error instanceof Error ? error.name : ''
    closeRecording(name === 'NotAllowedError' ? '麦克风权限被拒绝，请在浏览器中允许后重试'
      : name === 'NotFoundError' ? '未找到麦克风，请连接设备后重试' : '麦克风无法启动，请检查设备或浏览器后重试')
  }
}

function start() {
  if (recording || props.locked) return
  errorMessage.value = ''
  backend.value = undefined
  finalized.clear()
  phase.value = 'connecting'
  const url = new URL(`/api/ws/sessions/${encodeURIComponent(props.sessionId)}/audio`, window.location.href)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  const socket = new WebSocket(url)
  const active = recording = { socket }
  socket.onmessage = ({ data }: MessageEvent<string>) => {
    if (recording !== active) return
    let event: SpeechEvent
    try {
      event = JSON.parse(data)
    } catch {
      closeRecording('无法读取语音识别结果，请重试')
      return
    }
    if (event?.session_id !== props.sessionId) return
    switch (event.type) {
      case 'ready':
        backend.value = event.backend
        void capture(active, event.backend)
        break
      case 'interim':
        if (finalized.has(event.segment_id)) return
        if (interim.value?.segment_id !== event.segment_id || interim.value.revision < event.revision) interim.value = event
        break
      case 'final':
        if (finalized.has(event.segment_id)) return
        finalized.add(event.segment_id)
        if (interim.value?.segment_id === event.segment_id) interim.value = undefined
        if (event.text && backend.value) drafts.value.push({ id: event.segment_id, text: event.text, speaker: '', backend: backend.value })
        break
      case 'ended':
        closeRecording()
        break
      case 'error':
        closeRecording(event.message)
        break
    }
  }
  socket.onclose = () => { if (recording === active) closeRecording('语音连接已断开，请检查服务后重试') }
}

function stop() {
  const active = recording
  if (!active || phase.value === 'stopping') return
  if (phase.value !== 'listening') {
    closeRecording()
    return
  }
  phase.value = 'stopping'
  if (active.worklet) {
    active.stopTimer = window.setTimeout(() => {
      if (recording === active) closeRecording('音频采集未能结束，请重试')
    }, 2000)
    active.worklet.port.postMessage('flush')
  } else {
    releaseCapture(active)
    if (active.socket.readyState === WebSocket.OPEN) active.socket.send('stop')
  }
}

async function confirm(draft: Draft) {
  const text = draft.text.trim()
  if (!text || !draft.speaker || props.locked || submitting.value) return
  submitting.value = true
  if (await props.submit({ speaker: draft.speaker, text })) {
    drafts.value = drafts.value.filter((item) => item.id !== draft.id)
  }
  submitting.value = false
}

onBeforeUnmount(() => closeRecording())
</script>

<template>
  <section class="speech-input" aria-label="语音转写">
    <div class="speech-controls">
      <button v-if="phase === 'idle'" class="button button-secondary" type="button" :disabled="locked" @click="start"><Mic :size="16" />开始语音</button>
      <button v-else class="button button-secondary" type="button" :disabled="phase === 'stopping'" @click="stop">
        <Square :size="14" />{{ phase === 'listening' || phase === 'stopping' ? '结束语音' : '取消语音' }}
      </button>
      <span class="muted" role="status">{{ phaseLabels[phase] }}<template v-if="backend"> · {{ backend === 'mock' ? '模拟转写' : '本地语音识别' }}</template></span>
    </div>
    <p v-if="errorMessage" class="error-text" role="alert">{{ errorMessage }}</p>
    <p v-if="interim?.text" class="live-caption"><strong>临时字幕</strong> {{ interim.text }}</p>
    <div v-if="drafts.length" class="speech-drafts">
      <form v-for="draft in drafts" :key="draft.id" class="speech-draft" @submit.prevent="confirm(draft)">
        <label :for="`speech-text-${draft.id}`">待确认文字<template v-if="draft.backend === 'mock'"> · 模拟转写</template></label>
        <textarea :id="`speech-text-${draft.id}`" v-model="draft.text" rows="2" :disabled="locked || submitting" required></textarea>
        <div class="speech-controls">
          <select v-model="draft.speaker" aria-label="确认发言人" :disabled="locked || submitting" required>
            <option value="" disabled>选择发言人</option>
            <option>家长</option><option>学生</option><option>咨询师</option>
          </select>
          <button class="button button-plain" type="button" :disabled="locked || submitting" @click="drafts = drafts.filter((item) => item.id !== draft.id)">丢弃</button>
          <button class="button button-primary" type="submit" :disabled="locked || submitting || !draft.speaker || !draft.text.trim()">确认提交</button>
        </div>
      </form>
    </div>
  </section>
</template>

<style scoped>
.speech-input { flex: none; border-top: 1px solid var(--line); padding: 12px 14px; font-size: 13px; }
.speech-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.speech-drafts { max-height: min(175px, 27dvh); overflow-y: auto; }
.speech-draft { display: grid; gap: 8px; border-top: 1px solid var(--line); padding-top: 10px; margin-top: 10px; }
.speech-draft textarea, .speech-draft select { padding: 6px 8px; }
.speech-draft textarea { resize: vertical; }
.live-caption { background: var(--accent-tint); border-radius: 8px; overflow-wrap: anywhere; padding: 8px; margin: 8px 0 0; }
.live-caption strong { color: var(--accent-dark); margin-right: 4px; }
</style>
