# 中文实时语音转写演示

工作台将麦克风音频转成 16 kHz 单声道 PCM16，每 100 毫秒发送一帧。FastAPI 转发给独立的本地 sherpa-onnx 服务，并将识别结果推回工作台。最终文字进入可编辑的待确认区。咨询师选定角色并点击「确认提交」后，现有 `POST /sessions/{session_id}/turns` 接收修正后的文字，工作台继续刷新画像和推荐。

## 选型与环境

优先核对了 FunASR。它的官方实时部署环境为 Linux。这台 MacBook Pro 使用 Apple Silicon、16 GB 内存，内置麦克风为 48 kHz。选用 sherpa-onnx v1.13.8 的 macOS ARM64 运行时和 `sherpa-onnx-streaming-zipformer-small-ctc-zh-int8-2025-04-01` 中文模型，CPU 可直接运行。相比在本机另建 FunASR Linux 环境或为 WhisperLiveKit 选择和配置推理后端，这套方案有明确的原生流式端点协议。音频由浏览器重采样，无需安装 FFmpeg。运行时下载约 18 MB，模型压缩包约 21 MB，两者加上解压内容预留 150 MB 磁盘空间。[FunASR 实时部署](https://www.funasr.com/deploy/realtime.html) · [sherpa-onnx v1.13.8 发布](https://github.com/k2-fsa/sherpa-onnx/releases/tag/v1.13.8) · [中文流式模型](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/online-ctc/zipformer-ctc-models.html#sherpa-onnx-streaming-zipformer-small-ctc-zh-int8-2025-04-01-chinese)

## 启动

后端默认 `8000`，Vue 默认 `5173`，ASR 默认 `6006`。本机验收时原有服务占用了前两个端口，以下演示命令使用实测的 `8016` 和 `5186`。已有项目 PostgreSQL 时可直接使用。如果需要启动数据库，先按 [README](../README.md) 配好 `.env`，在项目根目录执行 `docker compose up -d --wait db`。演示入口会在临时 schema 中导入原工作簿，正常退出时清理该 schema。

### 1. 启动真实 ASR

macOS ARM64 示例。模型与外部运行时放在项目外的临时目录。

```bash
speech_dir=$(mktemp -d /tmp/huatu-asr.XXXXXX)
cd "$speech_dir"
runtime=sherpa-onnx-v1.13.8-osx-arm64-shared-no-tts
model=sherpa-onnx-streaming-zipformer-small-ctc-zh-int8-2025-04-01
curl -fL -o "$runtime.tar.bz2" "https://github.com/k2-fsa/sherpa-onnx/releases/download/v1.13.8/$runtime.tar.bz2"
curl -fL -o "$model.tar.bz2" "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/$model.tar.bz2"
tar -xjf "$runtime.tar.bz2"
tar -xjf "$model.tar.bz2"
"./$runtime/bin/sherpa-onnx-online-websocket-server" --port=6006 --sample-rate=16000 --num-threads=2 \
  --zipformer2-ctc-model="$model/model.int8.onnx" --tokens="$model/tokens.txt"
```

官方 C++ 服务会监听网卡。请在可信的演示环境运行，保持端口 `6006` 不对外开放，展示完成后关闭该进程。FastAPI 网关只接受本机连接和本地页面来源。[sherpa-onnx C++ 流式协议源码](https://github.com/k2-fsa/sherpa-onnx/blob/v1.13.8/sherpa-onnx/csrc/online-websocket-server-impl.cc)

另开终端，进入上一步创建的 ASR 目录。先用官方客户端逐帧验证模型。`is_final: false` 会在发送过程中出现，结束后能看到 `is_final: true`。

```bash
runtime=sherpa-onnx-v1.13.8-osx-arm64-shared-no-tts
model=sherpa-onnx-streaming-zipformer-small-ctc-zh-int8-2025-04-01
"./$runtime/bin/sherpa-onnx-online-websocket-client" --server-ip=127.0.0.1 --server-port=6006 \
  --seconds-per-message=0.1 --samples-per-message=1600 "$model/test_wavs/0.wav"
```

验收实体麦克风时，可在同一目录运行官方 `sherpa-onnx-microphone` 程序。确认终端获得 macOS 麦克风权限后口述测试句。

```bash
"./$runtime/bin/sherpa-onnx-microphone" --num-threads=2 \
  --zipformer2-ctc-model="$model/model.int8.onnx" --tokens="$model/tokens.txt"
```

### 2. 启动演示工作台

在项目根目录启动零收费演示入口。`sherpa` 模式运行真实的本地 ASR。标签抽取复用回归测试的固定模型响应，并走原有校验、画像存储和推荐计算。家长、学生发言使用固定场景原话，便于匹配到对应的测试响应。

```bash
SPEECH_BACKEND=sherpa SPEECH_ASR_URL=ws://127.0.0.1:6006 \
  uv run --locked --env-file .env python -m uvicorn speech_demo_fixture:app --app-dir tests \
  --host 127.0.0.1 --port 8016 --ws websockets-sansio --ws-max-size 8192
```

使用自己的已配置本地 LLM 和既有演示库时，按 README 准备项目数据，用 `app.main:app` 替换 `speech_demo_fixture:app --app-dir tests`。`SPEECH_BACKEND` 默认 `sherpa`。该入口继续使用现有 `LLM_*` 配置，确认家长或学生发言前应核对所配服务。咨询师发言按现有规则只记录文字。

在另一个终端启动前端，打开 [本地工作台](http://127.0.0.1:5186/)。真实模式使用工作台的「本地语音识别」标识。

```bash
cd frontend
npm ci
VITE_BACKEND_URL=http://127.0.0.1:8016 npm run dev -- --port 5186
```

无麦克风时，把第 2 步的 `SPEECH_BACKEND=sherpa` 改为 `SPEECH_BACKEND=mock` 并重启后端。该模式无需运行第 1 步，工作台标注「模拟转写」，开始后生成两版固定临时字幕，点击「结束语音」后生成固定草稿「重庆也可以考虑。」。

## 约三分钟的面试脚本

| 时间 | 操作和讲解 |
| --- | --- |
| 0:00–0:40 | 征得录音同意后新建会话，点击「开始语音」并允许麦克风。以家长的身份说「我们只考虑成都市的体制内岗位，尽量稳定，不希望经常出差。」说到一半时指给面试官看临时字幕及右侧画像。 |
| 0:40–1:20 | 等待自然断句或点击「结束语音」。校对待确认文字，补标点或修正识别错字，选择「家长」并确认。查看「工作城市」和候选岗位。固定响应演示中，此时应有 6 个候选。 |
| 1:20–2:10 | 再说「重庆也可以考虑」。校对后继续选择「家长」并提交。查看城市保留成都并新增重庆，固定响应下候选从 6 个增加到 11 个。也可以说「是不是只考虑成都」，选「咨询师」提交，展示该轮只记录发言。 |
| 2:10–3:00 | 解释临时字幕按片段版本覆盖，只有人工确认才走 `/turns`。演示停止录音或新建会话，确认不会残留上一会话的字幕或草稿。若环境麦克风不可用，切到 `mock` 模式，先手输第一轮家长原话，再用标注过的模拟字幕演示重庆增量。 |

## 协议与验收

浏览器使用同源 `/api/ws/sessions/{session_id}/audio`。Vite 升级 WebSocket 并去掉 `/api` 前缀。网关要求已存在的会话，接受二进制 PCM16 帧和文本 `stop`。单帧上限 6,400 字节，单次录音 90 秒，每个 FastAPI 进程同时接收两路。停止时麦克风工作线程先发送尾帧，网关再向 sherpa-onnx 发送 `Done`，收到 `Done!` 后结束连接。

| 服务端事件 | 字段与处理 |
| --- | --- |
| `ready` | `session_id`、`backend`。告知工作台是否需要打开麦克风。 |
| `interim` | `session_id`、`segment_id`、`revision`、`text`。新版完整文字覆盖同一片段的旧版。 |
| `final` | `session_id`、`segment_id`、`text`。基于 sherpa-onnx 的 `is_final`，同一片段只保留一份草稿。 |
| `error` / `ended` | 都包含 `session_id`，错误另含 `code`、`message`。释放麦克风、工作线程和连接。 |

```bash
HUATU_TEST_POSTGRES=0 HUATU_RUN_LIVE_LLM=0 uv run --locked python -m pytest -q -W error
HUATU_TEST_POSTGRES=1 HUATU_RUN_LIVE_LLM=0 uv run --locked --env-file .env python -m pytest -q -W error
cd frontend
npm run typecheck
npm run build
npm run test:speech
```

`npm run test:speech` 使用已安装的 Chrome，也可设置 `CHROME_PATH` 指定可执行文件。它启动随机本地端口并替换浏览器收到的 API 响应。覆盖临时字幕覆盖、最终字幕去重、编辑后才提交、拒绝麦克风权限、断线回收、旧会话隔离和提交失败保留草稿。

| 验证项 | 实测结果 |
| --- | --- |
| 真实 ASR / 官方客户端 | 官方中文样音逐帧传输成功。发送途中返回多版字幕，`Done` 后收到最终文字。 |
| 真实 ASR / Vue → FastAPI → sherpa-onnx | Chrome 虚拟麦克风输入 macOS 本地合成中文。本地测试观察到停止前 8 次字幕更新，首条字幕在首个 PCM 帧后约 0.74–0.77 秒，停止后约 0.08 秒收到最终文字。该时序只反映这一条测试音频。另用两句音频验证了自然断句和停止后释放音轨。 |
| 人工确认 / 隔离数据库 | 确认前没有 `POST /turns`。编辑文字并选择家长后提交一次，出现成都画像，候选从 20 个变为 6 个。另一次测试确认「重庆也可以考虑」后，城市追加重庆，候选从 6 个变为 11 个。咨询师提问没有改动画像。标签抽取使用固定模型响应。 |
| 模拟 ASR / Vue → FastAPI | 按模拟启动命令，Chrome 未请求麦克风，通过实际 Vite 代理收到固定字幕及最终草稿。确认重庆后候选从 6 个变为 11 个，岗位讲解和报告的本地回退也通过。 |
| 自动化回归 | Python 离线 90 通过、15 跳过，启用 PostgreSQL 后 104 通过、1 跳过（真实 LLM）。S-A 6 → 11、S-B 17、S-C 4 → 11。前端类型检查、构建及 4 项 Chrome 模拟测试通过。 |
| 实体麦克风 / 真实 LLM | 已尝试通过内置麦克风识别扬声器播放的测试句，未识别到目标词。真人现场口述、噪音下的准确率，以及真实 LLM 联合验收均待确认。 |

当前适合近距离单人轮流说话。请人工确认每条草稿与角色，短暂停顿可能切成多个片段。原始音频仅在内存中转发，不保存录音文件。临时字幕和待确认区随着会话或工作区切换清理。并发、长时会议及多人同时说话超出演示用途。
