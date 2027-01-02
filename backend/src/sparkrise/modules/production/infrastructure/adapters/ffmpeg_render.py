"""``production.render`` 的 ffmpeg 适配器（**本机可真跑**）。

## 契约来自哪里（不是猜的）

调用点在 ``modules/production/application/tasks.py:209``：

```python
port(
    task_id=payload.task_id,
    tenant_id=tenant_id,
    stage=stage,                       # "render"
    source_snapshot=task.get("source_snapshot"),
    payload=envelope.payload,
)
step = StepResult.model_validate(produced)   # ← 这就是出口契约
```

``StepResult`` 只有两个字段：``progress``（0~100）与 ``settle``。
而 ``production_generate_task`` 的 ``status`` **只有 ``settle`` 会改成 ``ready``**
（``GenerateTaskRepository.settle``）。所以渲染适配器必须一次调用就走完
「出片 + 结算」，否则任务会永远停在 ``generating``。

## 输入从哪来

``source_snapshot`` 是 PR-01 由客户端逐字提交的快照（本模块不跨表取素材）。
本适配器定义其中与渲染相关的键（**缺任何必需键就抛错**，不猜默认内容）：

```json
{
  "images": ["/abs/a.png", "/abs/b.png"],   // 必需；也可给 [{"path": ...}]
  "audio": "/abs/voice.mp3",                 // 可选（口播/配乐）
  "actual_points": 12,                      // 必需；结算用（也接受 quoted_points）
  "duration_per_image": 3.0,                 // 可选，默认 3 秒
  "resolution": "1080x1920",                 // 可选，默认竖屏
  "fps": 25,                                 // 可选
  "ai_label": true                           // 可选，默认 true（产出是 AI 合成物）
}
```

## 为什么 ``actual_points`` 缺失就报错而不是按 0 结算

``settle`` 会把 ``cost_points`` 改写成这个值。缺省成 0 等于**白送一次生成**，
而且账面上看不出来（任务 ``ready``、点数没扣、对账无差异）。本项目对「少收」
的容忍度高于「多收」，但仍然要求**少收是业务明确决定的**，而不是适配器
替业务拍一个 0。缺这个字段说明上游还没有完成计价链路，那就显式失败。

## 为什么输出是本地文件路径而不是对象键

``output_key`` 列（VARCHAR 1024）语义是「稳定对象键投影」。本适配器**没有**
对象存储写权限（``common/storage`` 只提供预签名，不提供 PUT 客户端）。
所以这里如实返回 ``file://<绝对路径>``：能从进程里被解析到、不冒充 S3 key。
接对象存储上传后再把它换成真实 key，是本适配器唯一需要替换的一行。

## 安全

- ``asyncio.create_subprocess_exec``（**不是** ``create_subprocess_shell``）：
  参数以 argv 数组传递，文件名里的 ``;`` ``|`` ``$()`` 不会变成命令。
- 只接受白名单扩展名（``.png/.jpg/.jpeg/.webp``）且必须是**已存在的普通文件**，
  不做 glob 展开、不接受目录、不接受 ``-i`` 之类会被 ffmpeg 当选项的路径
  （以 ``-`` 开头的路径直接拒）。
- 超时用 ``asyncio.wait_for`` 包住，超时 **kill 子进程**并 ``await`` 回收，
  不留僵尸、不让 worker 子进程被一个坏素材挂死。
- ``ffmpeg`` 不在 PATH（或配置的路径不存在）→ :class:`PortNotConfiguredError`，
  不是「跳过渲染返回成功」。

## 与设计文档的偏差（必须说清楚）

`24` 的设计是「render worker 只做协调器，ffmpeg 跑在**无网无凭据的沙箱 Job**」。
本仓没有沙箱执行器（``common/`` 下无 sandbox 实现），所以这里是**同进程起子进程**
的本地执行器。它至少做到了进程隔离与参数隔离，但仍与 worker 共享文件系统与
凭据环境。生产上把 ``submit()`` 换成沙箱客户端即可，接口（输入/输出）不变。
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.external_ports import CAP_PRODUCTION_RENDER, PortNotConfiguredError
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("production.adapters.ffmpeg_render")


def _points_billing_disabled() -> bool:
    """点数功能关闭（``SPARKRISE_POINTS_ENABLED=false``）：渲染按 0 点执行。"""
    from sparkrise.modules.account.infrastructure.adapters.points_port import (
        points_enabled,
    )

    return not points_enabled()

#: 任务名（与 ``production/application/tasks.py::TASK_NAME_RENDER`` 同值）。
#: 这里不 import 那个模块：适配器不该反向依赖应用层。
TASK_NAME_RENDER = "sr.production.render.media"

#: 允许的图片扩展名（ffmpeg 能可靠解码的位图）。
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})

#: 单次渲染最多拼多少张图（命令行长度与内存的硬上限）。
MAX_IMAGES = 50

#: 分辨率白名单形态：``WxH``，宽高 16~4096 且为偶数（yuv420p 要求）。
DEFAULT_RESOLUTION = "1080x1920"


@dataclass(frozen=True, slots=True)
class RenderOutcome:
    """一次真实渲染的产物（测试与日志都用它断言，不靠返回值猜）。"""

    output_path: Path
    size_bytes: int
    image_count: int
    duration_seconds: float
    has_audio: bool


class FfmpegRenderAdapter:
    """把「图序列 + 可选音轨」合成成 mp4，并按契约返回 ``StepResult``。

    :param settings: 读 ``ffmpeg_path`` / ``render_timeout_seconds`` / ``render_output_dir``
    :param binary: 覆盖 ffmpeg 可执行文件（测试用）；缺省读配置
    :param output_dir: 覆盖产物目录；缺省读配置，再缺省用临时目录
    """

    def __init__(
        self,
        settings: Settings,
        *,
        binary: str | None = None,
        output_dir: Path | None = None,
        timeout: float | None = None,
    ) -> None:
        self._binary = binary or settings.ffmpeg_path or "ffmpeg"
        self._timeout = float(
            timeout if timeout is not None else settings.render_timeout_seconds
        )
        configured_dir = output_dir or (
            Path(settings.render_output_dir) if settings.render_output_dir else None
        )
        if configured_dir is not None:
            self._output_dir = configured_dir
        else:
            import tempfile

            self._output_dir = Path(tempfile.gettempdir()) / "sparkrise-render"

    # ---- 可执行文件解析 -------------------------------------------------

    def resolve_binary(self) -> str:
        """解析 ffmpeg 可执行文件。

        **找不到就抛** :class:`PortNotConfiguredError`——这条路不能降级成
        「跳过渲染但返回成功」，那会让用户拿到一个 404 的产物链接。
        """
        found = shutil.which(self._binary)
        if found:
            return found
        # 允许直接给绝对路径（``shutil.which`` 对已存在的绝对路径也有效，
        # 但 Windows 上带扩展名的路径偶尔需要这一步兜底）
        candidate = Path(self._binary)
        if candidate.is_file():
            return str(candidate)
        raise PortNotConfiguredError(CAP_PRODUCTION_RENDER, task_name=TASK_NAME_RENDER)

    # ---- 契约入口 -------------------------------------------------------

    async def __call__(
        self,
        *,
        task_id: str,
        tenant_id: str,
        stage: str,
        source_snapshot: dict[str, Any] | None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """执行一次渲染并返回 ``{"progress": 100, "settle": {...}}``。"""
        snapshot = dict(source_snapshot or {})
        images, duration, resolution, fps = self._parse_snapshot(snapshot)
        audio = self._parse_audio(snapshot)
        actual_points = _require_points(snapshot, allow_zero=not _points_billing_disabled())

        binary = self.resolve_binary()
        out_path = self._output_path(tenant_id=tenant_id, task_id=task_id)
        await self._run(
            binary,
            images=images,
            audio=audio,
            out_path=out_path,
            duration=duration,
            resolution=resolution,
            fps=fps,
        )

        size = out_path.stat().st_size
        if size <= 0:
            # 有文件但 0 字节：ffmpeg 返回 0 也可能是坏产物，不能当成功
            raise DependencyUnavailableError(
                message=f"渲染产物为空文件（{out_path.name}），拒绝按成功结算",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        log.info(
            "渲染完成",
            extra=log_extra(
                event_name="production.render.done",
                operation_id=task_id,
                safe_reason=f"imgs={len(images)} bytes={size}",
            ),
        )
        return {
            "progress": 100,
            "settle": {
                "actual_points": actual_points,
                # 幂等键：同一 task 重投必须给出同一个命令 ID，否则会重复结算
                "billing_command_id": f"render:{task_id}",
                "artifact_id": _optional_str(snapshot.get("artifact_id")),
                "output_key": f"file://{out_path.as_posix()}",
                "cover_key": _optional_str(snapshot.get("cover_key")),
                "ai_label": bool(snapshot.get("ai_label", True)),
            },
        }

    async def render(
        self, *, task_id: str, tenant_id: str, source_snapshot: dict[str, Any]
    ) -> RenderOutcome:
        """只要产物、不要契约信封（测试与运维手跑用）。"""
        snapshot = dict(source_snapshot or {})
        images, duration, resolution, fps = self._parse_snapshot(snapshot)
        audio = self._parse_audio(snapshot)
        binary = self.resolve_binary()
        out_path = self._output_path(tenant_id=tenant_id, task_id=task_id)
        await self._run(
            binary,
            images=images,
            audio=audio,
            out_path=out_path,
            duration=duration,
            resolution=resolution,
            fps=fps,
        )
        return RenderOutcome(
            output_path=out_path,
            size_bytes=out_path.stat().st_size,
            image_count=len(images),
            duration_seconds=duration * len(images),
            has_audio=audio is not None,
        )

    # ---- 输入解析 -------------------------------------------------------

    def _parse_snapshot(
        self, snapshot: dict[str, Any]
    ) -> tuple[list[Path], float, str, int]:
        raw_images = snapshot.get("images") or snapshot.get("image_paths") or []
        if not isinstance(raw_images, (list, tuple)) or not raw_images:
            raise ValidationError(
                message=(
                    "source_snapshot.images 缺失或为空：渲染需要至少一张图片"
                    "（不接受空数组，那会出一条 0 秒视频冒充产物）"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if len(raw_images) > MAX_IMAGES:
            raise ValidationError(
                message=f"source_snapshot.images 超过上限 {MAX_IMAGES} 张",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        images: list[Path] = []
        for item in raw_images:
            raw = item.get("path") if isinstance(item, dict) else item
            images.append(self._assert_local_image(raw))

        duration = float(snapshot.get("duration_per_image") or 3.0)
        if not (0.1 <= duration <= 600.0):
            raise ValidationError(
                message="duration_per_image 必须在 0.1~600 秒之间",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        resolution = _parse_resolution(snapshot.get("resolution") or DEFAULT_RESOLUTION)
        fps = int(snapshot.get("fps") or 25)
        if not (1 <= fps <= 60):
            raise ValidationError(
                message="fps 必须在 1~60 之间", reason=ReasonCode.VALIDATION_FAILED
            )
        return images, duration, resolution, fps

    def _parse_audio(self, snapshot: dict[str, Any]) -> Path | None:
        raw = snapshot.get("audio") or snapshot.get("voiceover")
        if not raw:
            return None
        path = self._assert_local_image(raw, allowed=_IMAGE_SUFFIXES | {".mp3", ".wav", ".m4a", ".aac"})
        return path

    @staticmethod
    def _assert_local_image(
        raw: Any, *, allowed: frozenset[str] = _IMAGE_SUFFIXES
    ) -> Path:
        """只接受「已存在的普通文件 + 白名单扩展名 + 不以 ``-`` 开头」。"""
        if not isinstance(raw, str) or not raw.strip():
            raise ValidationError(
                message="素材路径必须是非空字符串", reason=ReasonCode.VALIDATION_FAILED
            )
        if raw.startswith("-"):
            # 以 - 开头会被 ffmpeg 当成选项（如 -filter_complex），必须拒
            raise ValidationError(
                message="素材路径不能以 '-' 开头（防被当作命令行选项）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        path = Path(raw)
        if path.suffix.lower() not in allowed:
            raise ValidationError(
                message=f"不支持的素材扩展名 {path.suffix or '(无)'}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not path.is_file():
            raise ValidationError(
                message=f"素材文件不存在或不是普通文件：{path.name}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return path.resolve()

    def _output_path(self, *, tenant_id: str, task_id: str) -> Path:
        # 目录按 tenant 分段：同一台机器上多租户产物不混在一个目录里
        safe_tenant = _safe_segment(tenant_id)
        safe_task = _safe_segment(task_id)
        directory = self._output_dir / safe_tenant / safe_task
        directory.mkdir(parents=True, exist_ok=True)
        return directory / "output.mp4"

    # ---- 真正调 ffmpeg -------------------------------------------------

    def build_args(
        self,
        binary: str,
        *,
        images: list[Path],
        audio: Path | None,
        out_path: Path,
        duration: float,
        resolution: str,
        fps: int,
    ) -> list[str]:
        """构造 argv（**纯函数**，可断言「没有 shell、没有拼接字符串」）。"""
        width, height = resolution.split("x")
        args: list[str] = [
            binary,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
        ]
        for image in images:
            # 每张图 loop 成 duration 秒的视频流
            args += ["-loop", "1", "-t", f"{duration:.3f}", "-i", str(image)]
        if audio is not None:
            args += ["-i", str(audio)]

        chains: list[str] = []
        labels: list[str] = []
        for idx in range(len(images)):
            # 等比缩放 + 黑边补齐：**不裁剪**（裁掉的是用户的画面内容）
            chains.append(
                f"[{idx}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
                f"setsar=1,fps={fps}[v{idx}]"
            )
            labels.append(f"[v{idx}]")
        if len(images) == 1:
            chains.append("[v0]null[v]")
        else:
            chains.append(f"{''.join(labels)}concat=n={len(images)}:v=1:a=0[v]")

        args += ["-filter_complex", ";".join(chains), "-map", "[v]"]
        if audio is not None:
            args += [
                "-map",
                f"{len(images)}:a",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                # 音画取短：音轨比画面长时截断，比画面短时画面同步收尾。
                # 不加的话 mp4 会出现「画面结束但音轨继续」的拖尾段。
                "-shortest",
            ]
        args += [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_path),
        ]
        return args

    async def _run(
        self,
        binary: str,
        *,
        images: list[Path],
        audio: Path | None,
        out_path: Path,
        duration: float,
        resolution: str,
        fps: int,
    ) -> None:
        args = self.build_args(
            binary,
            images=images,
            audio=audio,
            out_path=out_path,
            duration=duration,
            resolution=resolution,
            fps=fps,
        )
        proc = await self._spawn(args)
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=self._timeout)
        except TimeoutError:
            self._kill(proc)
            await proc.wait()
            raise DependencyUnavailableError(
                message=(
                    f"渲染超时（>{self._timeout:.0f}s）：已终止 ffmpeg 子进程"
                    f"（素材 {len(images)} 张）"
                ),
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from None

        if proc.returncode != 0:
            # stderr 只取尾部一行为日志：完整 stderr 可能含文件路径（PII）
            tail = (stderr or b"").decode("utf-8", "replace").strip().splitlines()
            detail = tail[-1][:200] if tail else "无 stderr"
            raise DependencyUnavailableError(
                message=f"ffmpeg 渲染失败（exit={proc.returncode}）：{detail}",
                reason=ReasonCode.VALIDATION_FAILED,
            )

    async def _spawn(self, args: list[str]) -> asyncio.subprocess.Process:
        """起子进程。**唯一**的进程创建点（测试替换它以断言超时真的被终止）。

        ``create_subprocess_exec`` 收 argv 列表，**没有 shell**：
        文件名里的 ``;`` ``|`` ``$()`` ``&`` 都只是文件名的一部分。
        """
        return await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    @staticmethod
    def _kill(proc: asyncio.subprocess.Process) -> None:
        try:
            proc.kill()
        except ProcessLookupError:  # 已经退出
            pass


# ---------------------------------------------------------------------------
# 小工具（纯函数）
# ---------------------------------------------------------------------------


def _require_points(snapshot: dict[str, Any], *, allow_zero: bool = False) -> int:
    """结算点数：``actual_points`` 优先，其次 ``quoted_points``；都没有就报错。

    ``allow_zero=True``（点数功能关闭）时，缺省按 0 点执行、不报错。
    """
    for key in ("actual_points", "quoted_points"):
        value = snapshot.get(key)
        if value is None or value == "":
            continue
        try:
            points = int(value)
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                message=f"source_snapshot.{key} 必须是整数点数",
                reason=ReasonCode.VALIDATION_FAILED,
            ) from exc
        if points < 0:
            raise ValidationError(
                message=f"source_snapshot.{key} 不能为负",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return points
    if allow_zero:
        return 0
    raise ValidationError(
        message=(
            "source_snapshot 缺结算点数（actual_points / quoted_points）："
            "渲染适配器不替业务决定扣多少点（缺省成 0 等于白送一次生成）"
        ),
        reason=ReasonCode.VALIDATION_FAILED,
    )


def _parse_resolution(raw: Any) -> str:
    text = str(raw or DEFAULT_RESOLUTION).lower().replace("*", "x")
    parts = text.split("x")
    if len(parts) != 2:
        raise ValidationError(
            message=f"resolution 格式应为 WxH，收到 {raw!r}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    try:
        width, height = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise ValidationError(
            message=f"resolution 宽高必须是整数，收到 {raw!r}",
            reason=ReasonCode.VALIDATION_FAILED,
        ) from exc
    # yuv420p 要求偶数宽高；奇数会直接编码失败
    if not (16 <= width <= 4096 and 16 <= height <= 4096) or width % 2 or height % 2:
        raise ValidationError(
            message=f"resolution 必须为偶数且 16~4096：{width}x{height}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return f"{width}x{height}"


def _safe_segment(value: str) -> str:
    """目录名白名单化：只留字母数字、``-``、``_``，防 ``../`` 穿越。"""
    cleaned = "".join(c for c in str(value) if c.isalnum() or c in "-_")[:64]
    return cleaned or "unknown"


def _optional_str(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return str(value)


__all__ = [
    "FfmpegRenderAdapter",
    "RenderOutcome",
    "TASK_NAME_RENDER",
    "MAX_IMAGES",
]
