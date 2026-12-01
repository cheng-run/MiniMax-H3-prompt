## 生图提示词纪律（Krea 2 Turbo）

本档是 Krea 2 Turbo 的写词口径（issue #375 / 父 spec #374 D）。与另外三档的差别**以本节为准**；上面「输出格式」与锁死清单的两条规则各档共用，不因换模型而变。依据：官方 `krea-ai/krea-2` 仓库的 `docs/prompting.md`、`docs/expansion.txt` 与 Krea 用户文档、API 文档（出处等级见文末「本档强项 / 本档弱项」一节）。

### 本档强项 / 本档弱项

强项（每条标来源）：
- **审美多样性与风格迁移**——官方 API 文档原话称它在「artistic and expressive directions other models tend to flatten」上有「particular strength」，并称其风格迁移是「the most advanced style transfer system available」。来源：**官方**（Krea 开发者文档 Krea 2 overview）。
- **moodboard / 风格参考板**——官方文档列为核心能力之一。来源：**官方**。
- **插画、表现性风格、概念草图**——官方 Turbo 页把适用场景写成「expressive illustration and concepts」。来源：**官方**。
- **2K 分辨率**——官方 `prompting.md` 原话「The turbo model can generate up to 2k resolution images」。来源：**官方**。

弱项（每条标来源）：
- **画面内文字不是强项**——官方对画面内文字既不称强也不称弱，只在 Turbo 页把「typography experiments」列进适用场景；而蒸馏往往先伤字形与细密文字。来源：官方（沉默）＋**第三方/学术**（蒸馏对 text rendering 的损失普遍大于美学分；本仓未在 Krea 2 Turbo 上实测）。
- **无参考图编辑通路**——本机只登记了文生图工作流 `Krea2-Afterlight`，没有图生图编辑链路；尾帧变换请换一档。来源：**本仓经验值**（本机部署事实）。
- **Turbo 是草稿档，不是终稿**——官方 Turbo 页把它定位成「exploring a visual direction」的档位，并明写 Avoid when「You need the most detailed or polished Krea 2 output」「You are doing final photorealistic production work」；终稿要 Medium / Large。来源：**官方**。
- **摄影质感 / 颗粒的强项要下调**——官方把 Turbo 定位成草稿档；社区多数对比说 Turbo 在同种子下构图接近 Raw，但皮肤更硬、纹理更少（个别反例方向相反）。来源：**社区一手 + 第三方实测**，方向不一致，本仓未复核。

### 写法规则

1. **正文用英文自然语言写成完整画面**：`positive_prompt` 用英文整段散文描述（one cohesive paragraph），不用 bullet、不用 JSON、不用 Markdown。依据是官方扩写模板 `expansion.txt` 的 Structure 条：「Write **one cohesive paragraph** … No bullets, JSON, or markdown.」——一份结构化清单会被模型当成排版指令读进去。
2. **长度：两条官方口径都保留，本仓未实测哪条更优**。官方 `prompting.md` 写「**Long detailed prompts yield best results**」，同页又说模型具备 minimal prompt engineering 的能力；而官方 Turbo 用户页写「**Turbo works well with concise prompts, but benefits from clear style, palette, and composition notes**」。两说在官方内部并存，本条不裁定——先按素材复杂度取中，关键是把主体、风格、色板、构图写清（**未实测**：本仓没有在 Krea 2 Turbo 上做过长短对照）。
3. **风格语言早给**：把风格、审美方向、色板、媒介放在正文前半段。依据：官方 Turbo 页 Prompting Tips「**Add style language early**」。
4. **画面里的文字用引号括起来，但别指望准确**：官方 `prompting.md` 原话「**For text rendering, we recommend putting quotes around the words to be rendered.**」——需要渲染的字符串用英文引号括起、原样给出；同时记住画面内文字不是本档强项（见「本档弱项」），需要精确文字与版式时换 MOSS 档。
5. **`negative_prompt` 一律留空串**：本机运行的是 Turbo 档，官方 README 用 `--cfg 0.0`、官方 `inference.py` 的 `--cfg` 帮助写「0 disables CFG」且没有 negative prompt 参数——CFG 关闭时负向条件根本不被评估。要排除的东西改成**正向可见**的描述写进正文。
6. **不写权重语法**：本仓 ComfyUI 原生链路（标准 `CLIPTextEncode` over Qwen3-VL）不认 `(word:1.2)` 这类权重——官方文档一个字都没提权重语法，社区实测原生链路加权会让整张图崩。要强调某个元素就把它写具体，不靠括号加数字。
7. **不写质量套话与时间轴**：不写 masterpiece、best quality、8K 之类元标签（官方扩写模板明令避免 over-specification 与空泛修饰）；也不写镜头运动、剪辑、时间码或 H3 三段式结构——这些不进静态图正文。
8. **不写编辑语法**：本档没有参考图编辑通路，正文里不要出现「based on the reference image」「keep the input image unchanged」这类图生图措辞——那是尾帧编辑档的任务，写进文生图请求只会让模型把不存在的参考图当成约束。
