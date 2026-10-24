# 语音模块调研：QQ 机器人怎么发语音、音色怎么来 / 怎么「融」

> 2026-10-21 调研。目的：在「发语音」这一块重新选型前，先看清开源社区现在的做法，特别是**音色是怎么固定下来、又怎么融合的**。
> 结论放在最后（§7）。

## 1. QQ 侧：语音是怎么发出去的

OneBot 11 里语音是 `record` 消息段：

```json
{"type": "record", "data": {"file": "base64://… 或 file:///… 或 http(s)://…"}}
```

- **NapCat 会自己做转码**：非 SILK 的音频（mp3/wav）传进去，NapCat 用自带的 FFmpeg 插件转成 SILK 再发；日志里会先出现「需要转换成 silk」，随后是「发送 -> 私聊 [语音 Ns]」。我们自己实测过这条链路能通（edge-tts 出 mp3 → record → QQ 显示语音）。
- **不用自己实现 SILK 编码**。有些插件为了保证兼容会自己转：`nonebot-plugin-gpt-sovits` 提供 `GPT_SOVITS_CONVERT_TO_SILK`，要求本机装 ffmpeg + [silk-cli](https://github.com/idranme/silk-cli)，把 `cli.exe` 放到 bot 根目录。
- 参考：[NapCat FFmpeg and Audio Processing](https://deepwiki.com/NapNeko/NapCatQQ/9.4-stream-api)、[nonebot-plugin-gpt-sovits](https://github.com/zhaomaoniu/nonebot-plugin-gpt-sovits)。

## 2. 开源 TTS / 声音克隆项目（星数取自 GitHub API，2026-10-21）

| 项目 | 星 | 许可 | 音色怎么来 | 情绪/韵律控制 | 备注 |
| --- | --- | --- | --- | --- | --- |
| [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) | 63.3k | MIT | 零样本 5s 参考；**1 分钟微调**后相似度/自然度更好 | 靠「换参考音频」间接控制（不同情绪配不同参考）；v3/v4 音色更贴参考 | 社区最常用于 QQ 机器人，API v2 支持 `aux_ref_audio_paths`（多参考）、`streaming_mode` |
| [CosyVoice](https://github.com/QwenAudio/CosyVoice)（Fun-CosyVoice 3.0） | 24.1k | Apache-2.0 | 3–10s 参考零样本克隆，跨语种 | **instruct**：语言/方言/情绪/语速/音量 | 双向流式，首包约 150ms；9 语言 + 18 种中文方言 |
| [IndexTTS](https://github.com/index-tts/index-tts)（IndexTTS-2.5） | 24.6k | 其他 | 单条参考音频克隆 | **音色与情感解耦**：情绪参考音频 / 8 维情绪向量 / `emo_text` / `emo_alpha` 调强度 | 最适合「同一个音色换情绪」，但自回归、推理偏慢 |
| [Fish-Speech](https://github.com/fishaudio/fish-speech) | 33.3k | 其他 | 10–30s 参考克隆 | 行内标签 `[whisper]` `[angry]` `[laughing]` | S2 单卡 H200 RTF 0.195；Drama 3 支持多角色场景 |
| [so-vits-svc](https://github.com/svc-develop-team/so-vits-svc) | 28.1k（2023-11 归档） | AGPL | **变声/音色转换**：把任意声音转成目标音色 | 靠输入音频的原始情绪 | 支持多说话人 + `spk_mix` 音色混合 |
| [RVC WebUI](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI) | 38.9k | MIT | 变声；**ckpt-merge 模型融合改变音色** | 跟输入音频 | 实时变声、生态大、有大量二次开发 |

## 3. QQ 机器人插件的语音模块长什么样

**NoneBot 系（nonebot-plugin-gpt-sovits）**
- 指令 `tts <文本> [-e 情绪] [-l 语言]` → 调本地 GPT-SoVITS `api_v2`（默认 `127.0.0.1:9880`）→ 拿音频 → `MessageSegment.record`。
- 情绪：配置 `GPT_SOVITS_EMOTION_MAP`，**每个情绪是一组「示例文本 + 参考音频路径」**，切换情绪 = 换参考音频；语言可选中/英/日/混合。
- 可选 `streaming_mode`、`temperature`、`text_split_method`、`speed_factor`。

**AstrBot 系（astrbot_plugin_GPT_SoVITS 等）**
- 三种触发：①指令转语音；②Bot 回复后**按概率**自动转语音；③注册成 **LLM 工具**，让模型自己决定要不要发语音。
- 情绪：关键词匹配或「先让 LLM 判情绪」→ 映射到对应语音参数条目（内置「温柔/开心/生气」等）。
- 插件只负责「文本 → 音频 → 平台消息」，TTS 后端可以是 GPT-SoVITS / Edge TTS / Fish Audio / OpenAI / Qwen3-TTS，换后端只改 provider 配置。
- 参考：[Zhalslar/astrbot_plugin_GPT_SoVITS](https://github.com/Zhalslar/astrbot_plugin_GPT_SoVITS)、[多引擎 TTS 插件](https://github.com/miku05231/astrbot_plugin_translate_tts)。

**共同套路**
1. 文本先「口语化」（去 Markdown、短句、加语气词）；
2. TTS 合成（本地 API 或云）；
3. 选一个情绪/音色档位（本质是换参考音频或 instruct 参数）；
4. 发 `record` 段，让 NapCat 转 SILK；
5. 失败静默回退成文字。

## 4. 「音色融合」到底有几种做法

### 4.1 换参考音频（最常见，不是真融合）
零样本克隆的音色完全由参考音频决定。所谓「给她一个音色」= 准备一段 5–10s 的干净人声。
多情绪时准备多段参考（温柔/撒娇/生气/低落），靠换参考实现「音色不变、语气变」。GPT-SoVITS 的 `aux_ref_audio_paths`（多参考）、nonebot/AstrBot 插件的 emotion map 都是这个思路。

### 4.2 少样本微调（音色更稳）
GPT-SoVITS 用 1 分钟数据微调，音色相似度和稳定性明显好于纯零样本；代价是要 GPU 训练（几十分钟）。

### 4.3 音色向量线性混合（真正的「融」）
把两个说话人的 speaker embedding 加权：

```
s_mix = α · s_A + (1 − α) · s_B
```

- GPT-SoVITS 结构上可行（音色是推理时注入的条件向量），但官方 API 不直接暴露 embedding，需要改推理代码；
- 已知问题：两人音高/共振峰差太多时，混合音色会糊、发机器人音；建议同性别、音域接近，先做响度归一化/去噪/统一采样率；
- 社区结论：能造出「不属于任何真人」的新声线，但需要调 α 和试听。

### 4.4 so-vits-svc 的 `spk_mix_map`（按时间轴混合）
原始实现允许按时间轴给多个说话人分配权重，内部自动归一化：

```python
spk_mix_map = {
    0: [[0., 0.5, 1, 0.5], [0.5, 1, 0.5, 1]],   # 前半段 A→A/B 各半，后半段 A/B 各半→B
    1: [[0., 0.35, 1, 0.5], [0.35, 0.75, 0.75, 1], [0.75, 1, 0.45, 1]],
}
```

同一句话里音色可以渐变（A 慢慢变成 B）。这是「融合」最原生的实现，但 so-vits-svc 已归档，且是变声不是 TTS。

### 4.5 RVC 模型融合（ckpt-merge）
把两个针对同一底模微调的 RVC 模型权重做平均，得到「混合音色」的变声模型。RVC README 明确写了「可以通过模型融合来改变音色（ckpt 处理选项卡里的 ckpt-merge）」。门槛比改 embedding 低，是社区做「融合音色」最常用的路。

### 4.6 TTS + 变声 两段式
先让任意 TTS 出声（情绪、韵律由 TTS 决定），再用 RVC/so-vits-svc 把音色转成目标（或融合音色）。QQ 机器人圈里大量「AI 翻唱 / 拟声」就是这么做的；好处是音色库和 TTS 解耦，坏处是多一层延迟和音质损失。

## 5. 云服务的声音复刻（不用 GPU 的路）

| 服务 | 样本要求 | 计费 | 备注 |
| --- | --- | --- | --- |
| 阿里百炼 Qwen-Audio-TTS / CosyVoice 声音复刻 | 10–20s（≤60s、≤10MB、≥16kHz） | **创建免费**，合成按目标模型计费 | `voice_id` 绑定 `target_model`，换模型要重建；单账号 1000 个；有 HTTP/SDK |
| MiniMax speech-02 / voice cloning | 约 10s | 按字符/调用 | 社区口碑好，中文自然 |
| 火山引擎「声音复刻 2.0」 | 数秒–数十秒 | 按量 | 国内合规链路完整 |

参考：[Alibaba Cloud Voice cloning](https://www.alibabacloud.com/help/en/model-studio/voice-cloning-user-guide)、[MiniMax voice cloning](https://replicate.com/minimax/voice-cloning/readme)、[火山声音复刻](https://www.volcengine.com/product/voicecloning)。

云端**不能**做 embedding 融合；要「融」只能自己训/自己改推理。

## 6. 我们之前的实测结论（已删除的那一版）

- edge-tts（微软在线）能跑通整条 record 链路，但吐字太规整、没有情绪起伏，听感「人机味」，已放弃。
- 通义 `qwen3-tts-flash`（DashScope）比 edge 自然一点，但只有预置音色、没有参考音频克隆；口语化改写 + 短句能明显改善，仍不够「像她」。
- 结论：**音色的关键在参考音频/克隆，不在换哪个预置音色。**

## 7. 给本项目的方案（本机无 NVIDIA GPU）

**硬约束**：本机是 AMD 集显，跑不动 GPT-SoVITS / IndexTTS2 / CosyVoice 的实时推理；要么用云，要么租 GPU。

### 方案 A：云声音复刻（最快，推荐先做）
1. 准备 10–20s 干净女声样本（**必须是自有/授权声音**；不要克隆真人或明星）。
2. DashScope 声音复刻 → 拿到 `voice_id`（绑定 `cosyvoice-v3.5-flash` 或 `qwen-audio-3.1-tts-flash`）。
3. 合成时按 `mood` 选 instruct 参数（语速/情绪/音量），配合口语化改写和随机停顿。
4. 发 `record` 段，NapCat 转 SILK（已验证）。
- 成本：按字符计费，远低于图像；不动本机硬件。
- 局限：音色是「那段样本」，不能融合；情绪控制取决于模型的 instruct 能力。

### 方案 B：租 GPU + 自建 GPT-SoVITS（要独有音色/要融）
1. 租 4090（约 ¥1.5–2/小时），部署 GPT-SoVITS `api_v2`。
2. 两个方向：
   - **不融合**：1 分钟数据微调，音色最稳；
   - **融合**：两个参考音频按 α 混合（改推理代码），或走 RVC ckpt-merge 造「原创声线」。
3. 远程 API 暴露给本机桥接，加缓存和超时；合成失败回退文字。
- 成本：一次性训练 1–2 小时 + 每次推理按租用时间摊。

### 方案 C：TTS + 变声（如果已经有喜欢的音色源）
云 TTS 出声 → 本地/远程 RVC 转音色 → record。适合「想要某个特定音色但不想训 TTS」。

### 情绪怎么接
- 现有 mood 是三维（valence / arousal / energy），映射到：
  - 语速（arousal/energy → rate）
  - 音高（valence → pitch 微调，±2 半音以内）
  - 停顿（energy 低 → 加长句间停顿）
  - 情绪标签/参考音频（低落 → 慢、轻、少起伏；兴奋 → 快、亮）
- IndexTTS2 的 8 维情绪向量最接近这个需求；云方案则靠 instruct 文本（「用有点困、轻轻的声音说」）。

### 落地顺序建议
1. 先做**文字口语化 + 情绪映射表**（不依赖 TTS，也能让以后的语音更自然）。
2. 用方案 A 打通「按 mood 合成 + record 发送」全链路，验证听感。
3. 听感不够再上方案 B/C；把 provider 做成可切换（edge / dashscope_clone / gpt_sovits / rvc），和生图一样双引擎。

### 风险
- **声音授权**：克隆真人声音需授权；平台对高频语音私聊有风控，语音比例要低。
- QQ 语音有时长限制（具体上限随版本），合成要分段。
- 云 TTS 断网/限流要静默回退文字，避免「她答应了发语音却没发」。

## 8. 参考链接

- [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) · [CosyVoice](https://github.com/QwenAudio/CosyVoice) · [IndexTTS](https://github.com/index-tts/index-tts) · [Fish-Speech](https://github.com/fishaudio/fish-speech)
- [so-vits-svc](https://github.com/svc-develop-team/so-vits-svc) · [RVC WebUI](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI)
- [nonebot-plugin-gpt-sovits](https://github.com/zhaomaoniu/nonebot-plugin-gpt-sovits) · [astrbot_plugin_GPT_SoVITS](https://github.com/Zhalslar/astrbot_plugin_GPT_SoVITS)
- [NapCat FFmpeg/音频处理](https://deepwiki.com/NapNeko/NapCatQQ/9.4-stream-api) · [silk-cli](https://github.com/idranme/silk-cli)
- [阿里云声音复刻](https://www.alibabacloud.com/help/en/model-studio/voice-cloning-user-guide) · [MiniMax voice cloning](https://replicate.com/minimax/voice-cloning/readme) · [火山声音复刻](https://www.volcengine.com/product/voicecloning)
- 音色混合原理（embedding 线性插值及风险）：[GPT-SoVITS 多人混合语音](https://blog.csdn.net/weixin_30598047/article/details/156229772)
