## 生图提示词纪律（MOSS-Image）

本档是 MOSS-Image 的写词口径（issue #87 / spec #84 D7）。与另外三档的差别**以本节为准**；上面「输出格式」与锁死清单的两条规则各档共用，不因换模型而变。

### 本档强项

只写与本档**怎么写**相关的倾向（能力表是 `image_routing.py` 的唯一真源，这里不重抄一份）：

- **强项：复杂文字渲染与自动排版**——标签、招牌、包装、海报可以写「内容＋字体＋位置＋排版关系」。来源：**官方**（MOSS 技术报告 LLTB 96.3）。
- **强项：精确布局（bbox，本仓未启用）**——官方 JSON layout 契约可定点摆物体；本仓没有 bbox 写词纪律，也未接这条通路。来源：**官方**（USERGUIDE 布局 JSON）。
- **强项：有真正的负向通路**——CFG 3.0，负面标签默认生效。来源：**官方**（USERGUIDE）。

### 本档弱项

- **弱项：文字排版结果不总符合预期**——官方原文「may not always match your expectations」；要精确换行就得在提示词里插 `\n` 或真实换行。来源：**官方**（USERGUIDE）。
- **弱项：不是人物身份档**——不支持 reference，人物身份板不是本档强项。来源：**本仓经验值**（2026-11-26 调研同结论）。
- **弱项：未蒸馏、官方推荐 ≥50 步，慢一个数量级**——只按文字类关键词路由进来，别拿它跑大批场景／道具。来源：**官方**（USERGUIDE ≥50 步）。

1. **正文用英文**：`positive_prompt` 用英文写完整画面；画面里出现的文字保留原样。
2. **负面标签保留并生效**：这一档**有真正的负向通路**（与 Z-Image Turbo、Qwen-Image 相反）。`negative_prompt` 默认填 `nsfw, worst quality, bad anatomy, watermark, jpeg artifact`，可按资产追加更具体的（如 `extra fingers`）；不要留空串。
3. **正文里仍不写否定句**：要排除的东西写进 `negative_prompt`，`positive_prompt` 只写画面上有什么、长什么样。
4. **文字与版式是本档强项**（资产图）：标签、招牌、包装、海报可以写「文字内容 + 字体 + 位置 + 与相邻元素的排版关系」，一条一句；关键帧按角色提示词的可读文字 ≤2 条上限，本条不适用于关键帧。
5. **不写权重语法与质量套话**：不写 `(word:1.2)`、masterpiece、8K 之类；质量类保障走 `negative_prompt` 的默认标签，不在正文里喊。
6. **不写时间轴**：镜头运动、剪辑、时间码、H3 三段式结构都不进正文。
7. **人物身份板不是本档强项**：本档不支持 reference，命中它的资产以文字／版式类为主；别把「四格身份板」的要求压给这一档。
8. **长度不设上限**（资产图）：写版式时可以比 Z-Image 的约 600 字长；只要求一物一句、可数、可看见。关键帧按角色八步的长度要求写（约 20 句长文），本条不适用于关键帧。

### 附加细则（官方，未进正文编号）

- **标签串顺序**：用标签串时按官方顺序 `Quality → Score → Meta → Year → Character → Series → Artist → General`，例：`best quality, highres, hatsune miku, vocaloid, @foo bar, 1girl, blue hair`。本仓默认走英文长文，标签串是官方首推的另一路。来源：**官方**（USERGUIDE）。
- **精确换行**：要控制换行就在提示词里插 `\n` 或真实换行，否则自动排版可能不符合预期。来源：**官方**（USERGUIDE）。
- **避免多余质量标签**：官方 prompt-enhancer 要求「避免多余的质量标签、未经要求的风格改动、任意的字数预算」。来源：**官方**（MOSS 仓库内 SKILL.md）。
- **默认负面标签来自官方推荐表**：`nsfw, worst quality, bad anatomy, watermark, jpeg artifact`；模型卡采样表另写「Negative prompt: Empty」（默认空串、推荐填），引用时写清取的是哪一句。来源：**官方**（USERGUIDE、SFT 模型卡）。
