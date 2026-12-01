"""生图模型分配：读项目根 ``config/image.yaml``（issue #87 / 父 spec #84 D8）。

同一份文件管两件事、两个读取口：
- **三档资产图**（人物／道具／场景）→ ``load_image_settings``，决定每类参考图用哪个模型；
- **关键帧**（首帧／尾帧）→ ``load_frame_image_model``，决定关键帧提示词按哪一档的
  写词纪律与画布出（2026-10-30 用户裁定：默认 Qwen-Image 2.1）。

下面这段是原三档分配的说明。


三档 = 人物／道具／场景，各选一个生图模型（可选值见 ``IMAGE_MODEL_KEYS``：``z_image`` /
``qwen`` / ``moss`` / ``krea2``）。选中值同时
决定该档出词请求要追加哪一份纪律块（``prompts/image_prompt_disciplines/<模型>.md``）。
默认分配来自 spec #84 D8 的外部调研结论：人物参考与转身板 Qwen 最强、道具与场景 Z-Image
够用且许可最宽松。

**为什么进配置而不写死在节点里**：换模型是这台机器的部署现实（用户经常换本地模型），
写死意味着换一次要改代码。读取口与 ``workflow_config`` / ``library_config`` 同一口径：
缺文件／缺键回落默认（没写不构成走不下去），**写了的非法值大声报**——把模型名拼错却
静默回默认，用户会以为改了、实际一直按旧模型的口径出词，且不报错。

**许可前提是交付红线**：``qwen`` 是 Qwen Research License，**仅限非商用**；商用前把
``character`` 切到 ``z_image`` 或 ``moss``。这条写进默认配置文件的注释里（spec #84 要求）。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml
from . import paths
from .errors import ConfigError

# 配置文件落点由路径模块唯一产出（#237）：开发态仓库 ``config/``，冻结态 ``data/config/``。
# 不 import ``config``：那会连带实例化模型配置（读 agent.yaml + .env），而本模块只关心
# 这三档分配。
IMAGE_CONFIG_PATH = paths.image_config_path()

# 三档资产的键。与 ``generation.KIND_LABELS`` 的键**同一组**（值是那边的中文标签，
# 由 ``nodes`` 逆映射取键），不另立第二套命名。
IMAGE_KINDS = ("character", "prop", "scene")

# 关键帧（首帧/尾帧）的生图模型键。**它不是第四档资产**：出的是整片的关键帧，不进
# 素材循环、没有逐张改模型的菜单，所以不能并进 ``IMAGE_KINDS``（并进去会让素材循环
# 凭空多出一档、``KIND_LABELS`` 的逆映射也找不到它）。但它与三档住在同一个 image.yaml：
# 换模型只改一处，且同一个值域 ``IMAGE_MODEL_KEYS``。
FRAME_IMAGE_KEY = "frame"

# 关键帧的默认档。2026-10-30 用户裁定：本地部署三个生图模型，关键帧用 Qwen-Image 2.1
# ——资产图那条线当时只有 Z-Image 一档，关键帧词因此一直是中文长文（实跑 707/771 字），
# 与 Qwen 的英文长文口径相反，且不报错。要改就是这一行或配置文件里的 ``frame:``。
DEFAULT_FRAME_IMAGE_MODEL = "qwen"

# 可选模型。值同时是纪律文件名（``prompts/image_prompt_disciplines/<值>.md``）——
# 清单只有这一处定义，纪律读取口与本模块共用，避免「配置认它、纪律文件没有」。
# ``krea2`` 是第四个加入的档（issue #375 / spec #374 D）：本机已部署 Krea 2 Turbo
# （``krea2_turbo_int8_convrot`` ＋ ``qwen3vl_4b`` ＋ 借 ``qwen_image_vae``），工作流
# ``Krea2-Afterlight`` 也已在 ComfyUI 里登记。放在**末尾**而不是插在中间：档位序号
# 出现在素材循环菜单里（``ui/wizard`` 按本元组枚举），插中间会让既有菜单编号整体挪位。
IMAGE_MODEL_KEYS = ("z_image", "qwen", "moss", "krea2")

# 旧键位 → 现行键位（issue #146）。``zimage`` 只在**读入**时归一：配置、brief 画布键、
# 旧 bundle 里都可能写着它；新写一律 ``z_image``。放在词表旁边而不是各读取口各写一份，
# 否则改名时总有一处静默不认旧值（「未知模型」或更糟：按默认档出词）。
LEGACY_IMAGE_MODEL_ALIASES: Mapping[str, str] = {"zimage": "z_image"}


def canonical_image_model(name: object) -> str:
    """把模型键归一到现行键位；未知值原样返回，交给各自的值域校验报错。"""
    key = str(name or "")
    return LEGACY_IMAGE_MODEL_ALIASES.get(key, key)


# 展示名：终端与产物里说人话用（#88 的出词横幅也取它）。
IMAGE_MODEL_LABELS: Mapping[str, str] = {
    "z_image": "Z-Image Turbo",
    "qwen": "Qwen-Image 2.1",
    "moss": "MOSS-Image",
    # 本机部署的是蒸馏版，名字里写 Turbo 是有意的：官方把 Turbo 定位成草稿档
    # （Medium/Large 才是终稿，issue #375 票面），横幅上必须让人看见这一点。
    "krea2": "Krea 2 Turbo",
}

# spec #84 D8 的默认分配：人物 Qwen、道具与场景 Z-Image。
DEFAULT_IMAGE_MODELS: Mapping[str, str] = {
    "character": "qwen",
    "prop": "z_image",
    "scene": "z_image",
}

# 「不带模型信息的调用走哪一档」。issue #87 之前只有 Z-Image 一个生图模型，历史调用点
# （AI 改词等）沿用那次的行为。**它属于模型词表，与 ``IMAGE_MODEL_KEYS`` 同住一处**——
# 让 tools 层另立一份就是第二个家，默认档改名时会有一处静默指向不存在的纪律文件。
DEFAULT_IMAGE_MODEL = "z_image"

# Z-Image 档自己的键（issue #148）。它与 ``DEFAULT_IMAGE_MODEL`` 值相同，但**语义不同**：
# 检查器里那五类判据绑的是 Z-Image 的实测事实（ADR 0018），不是「默认档」这个位置——
# 用户把默认档换成 Qwen 时，判据不能跟着搬过去（否则 Qwen 会挨一片假警告、Z-Image 反
# 而只剩套话一类）。判据认这个常量，不认默认档。
Z_IMAGE_MODEL = "z_image"

# 许可红线（spec #84 D8）：Qwen-Image 2.1 是 Qwen Research License，**仅限非商用**。
# 这句话必须出现在**出词横幅**上（issue #88 AC5）——只写在配置文件注释里，用户在终端
# 上看不见，等于没写；而选错档的代价是一份不能交付的商用素材。
QWEN_LICENSE_NOTE = (
    "Qwen-Image 2.1 是 Qwen Research License，**仅限非商用**；"
    "商用前把这一档换成 Z-Image Turbo 或 MOSS-Image（Apache-2.0）")

# 「哪些模型带许可提示」的**唯一声明**：横幅按模型查这张表，不在 ui 里写
# ``if model == "qwen"``——那样加第二档受限模型（或改键名）时，横幅会静默地不再提示，
# 而那正是这笔交付红线要防的失败形态。没有条目的模型（Z-Image / MOSS）是 Apache-2.0，
# 印一遍提示只是噪音，真正受限的那一次反而看不见。
LICENSE_NOTES: Mapping[str, str] = {"qwen": QWEN_LICENSE_NOTE}


@dataclass(frozen=True)
class ImageSettings:
    """一份生效的三档分配：资产类 → 生图模型键。"""

    models: Mapping[str, str]

    def model_for(self, kind: str) -> str:
        """取某一档的模型；未知档报错（与 ``IMAGE_KINDS`` 同一口径）。"""
        if kind not in IMAGE_KINDS:
            raise ConfigError(
                f"资产类型无效：{kind!r}（只认 {', '.join(IMAGE_KINDS)}）")
        return self.models[kind]


def image_model_label(model: str) -> str:
    """模型的展示名；未知模型报错——拿不到标签说明值域已经错了，别拿原始键凑合。"""
    try:
        return IMAGE_MODEL_LABELS[canonical_image_model(model)]
    except KeyError:
        raise ConfigError(
            f"生图模型无效：{model!r}（只认 {', '.join(IMAGE_MODEL_KEYS)}）") from None


def load_image_settings(path: str | Path | None = None) -> ImageSettings:
    """读一份三档分配；``path`` 为空时读生效路径 ``IMAGE_CONFIG_PATH``。

    生效路径**在调用时**从模块变量取（不缓存、不在 import 时求值）：测试要能把它换到
    临时文件上验证「改配置即改分配」，缓存或提前求值都会让那条守卫变成假的。
    """
    config_path = Path(path) if path is not None else IMAGE_CONFIG_PATH
    raw: Any = {}
    if config_path.exists():
        with open(config_path, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"生图模型配置必须是映射：{config_path}")

    # 拼错的档名（如 characters）若静默略过，用户会以为改了、实际还是默认——所以要报。
    # ``frame`` 是同一份文件里的第四个键（关键帧模型），但它不属于三档资产：允许出现、
    # 不参与这里的分配。把它当未知字段拦下，等于用户一写关键帧模型就连资产配置都读不了。
    unknown = set(raw) - set(IMAGE_KINDS) - {FRAME_IMAGE_KEY}
    if unknown:
        raise ConfigError(
            f"生图模型配置里有未知字段：{', '.join(sorted(unknown))}"
            f"（只认 {', '.join((*IMAGE_KINDS, FRAME_IMAGE_KEY))}）：{config_path}")

    models: dict[str, str] = {}
    for kind in IMAGE_KINDS:
        value = raw.get(kind)
        if value is None:
            models[kind] = DEFAULT_IMAGE_MODELS[kind]
            continue
        models[kind] = _parse_model_value(kind, value, config_path)
    return ImageSettings(models)


def _parse_model_value(key: str, value: Any, config_path: Path) -> str:
    """一个模型键的取值校验。三档与关键帧**共用这一处**：两处各写一份时，值域或
    报错口径迟早只改到一边（本仓「同一契约两处口径」）。
    """
    if not isinstance(value, str) or not value.strip():
        # 写了就必须是非空字符串：`character:` 留空是「本想改却漏了值」，
        # 静默回默认会把笔误藏起来（同 workflow.yaml 的纪律）。
        raise ConfigError(
            f"生图模型配置 {key} 必须是非空字符串：{value!r}（{config_path}）")
    model = canonical_image_model(value.strip())
    if model not in IMAGE_MODEL_KEYS:
        raise ConfigError(
            f"生图模型配置 {key} 的值无效：{model!r}"
            f"（只认 {', '.join(IMAGE_MODEL_KEYS)}）：{config_path}")
    return model


def load_frame_image_model(path: str | Path | None = None) -> str:
    """关键帧（首帧/尾帧）用哪个生图模型键；缺文件/缺键回落 ``DEFAULT_FRAME_IMAGE_MODEL``。

    与 ``load_image_settings`` 同一套读取口径（现读、缺省回落、写错大声报）：帧提示词的
    写词纪律与画布都随这个值走，静默回默认会让用户以为换成 Qwen 了、实际还按 Z-Image
    的中文口径出词——产物照常生成，只是英文长文那条质量丢了。
    """
    config_path = Path(path) if path is not None else IMAGE_CONFIG_PATH
    raw: Any = {}
    if config_path.exists():
        with open(config_path, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"生图模型配置必须是映射：{config_path}")
    value = raw.get(FRAME_IMAGE_KEY)
    if value is None:
        return DEFAULT_FRAME_IMAGE_MODEL
    return _parse_model_value(FRAME_IMAGE_KEY, value, config_path)


def image_model_for(kind: str) -> str:
    """某一档当前生效的模型键（每次读盘，见 ``load_image_settings`` 的时点说明）。"""
    return load_image_settings().model_for(kind)


__all__ = [
    "DEFAULT_FRAME_IMAGE_MODEL", "DEFAULT_IMAGE_MODEL", "DEFAULT_IMAGE_MODELS",
    "FRAME_IMAGE_KEY", "IMAGE_CONFIG_PATH", "IMAGE_KINDS", "IMAGE_MODEL_KEYS",
    "IMAGE_MODEL_LABELS", "ImageSettings", "LEGACY_IMAGE_MODEL_ALIASES", "LICENSE_NOTES",
    "QWEN_LICENSE_NOTE", "canonical_image_model", "image_model_for", "image_model_label",
    "load_frame_image_model", "load_image_settings", "Z_IMAGE_MODEL",
]
