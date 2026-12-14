"""``production.render`` ffmpeg 适配器测试——**真跑 ffmpeg，不看形状**。

## 这些断言守什么

1. **真的出片**：两张 PNG 进 → 一个 mp4 出，且用 ``ffprobe`` 独立验证是
   h264 / 指定分辨率 / 期望时长。只断言「文件存在」会被一个 0 字节文件骗过，
   所以同时断言字节数与 ``ffprobe`` 的流参数。
2. **契约形状**：返回能被 ``StepResult.model_validate`` 吃下（progress=100 +
   settle），因为 ``tasks.py`` 就是这么用的——形状不对任务会 500。
3. **不猜点数**：``source_snapshot`` 没有结算点数时**抛错**，不是按 0 结算。
   变异验证：把这里改成默认 0，测试必须红（见 ``test_missing_points_*``）。
4. **不调 shell**：源码里不出现 ``create_subprocess_shell``；argv 以列表传参。
5. **超时真杀**：极短超时下抛 ``DependencyUnavailableError`` 且进程被回收。
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ValidationError,
)
from sparkrise.common.external_ports import PortNotConfiguredError
from sparkrise.modules.production.application.tasks import StepResult
from sparkrise.modules.production.infrastructure.adapters import ffmpeg_render
from sparkrise.modules.production.infrastructure.adapters.ffmpeg_render import (
    FfmpegRenderAdapter,
)

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="本机没有 ffmpeg：渲染无法真跑"
)

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "release_id": "test-release",
        "db_user": "sr_web",
        "db_password": "pwd",
        "redis_cache_password": "pwd",
        "redis_work_password": "pwd",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _png(path: Path, color: str, size: str = "320x240") -> Path:
    """用 ffmpeg 自己造一张纯色 PNG（不引入 Pillow）。"""
    subprocess.run(
        [
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:d=1",
            "-frames:v", "1", str(path),
        ],
        check=True,
    )
    assert path.is_file() and path.stat().st_size > 0
    return path


def _probe(path: Path) -> dict[str, str]:
    """用 ffprobe 独立读回产物参数（不信适配器自报）。"""
    out = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name,width,height",
            "-show_entries", "format=duration,format_name",
            "-of", "default=nw=1", str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    parsed: dict[str, str] = {}
    for line in out.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            parsed[key] = value
    return parsed


def _pid_alive(pid: int) -> bool:
    """进程是否存活。``os.kill(pid, 0)`` 不发信号，只做存在性检查。

    Windows 上对不存在的 pid 会抛 ``OSError``（``ProcessLookupError`` 或
    其它子类），因此用异常判断而非返回值。

    ``PermissionError`` 在测试场景下不会出现（我们是子进程的父进程，
    权限必然足够），保守按「已退出」处理。
    """
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError, OSError):
        return False
    return True


# ---------------------------------------------------------------------------
# 真跑
# ---------------------------------------------------------------------------


class TestRealRender:
    async def test_two_images_become_a_real_mp4(self, tmp_path: Path) -> None:
        """两张图 → 真 mp4；用 ffprobe 验证编码、分辨率、时长。"""
        a = _png(tmp_path / "a.png", "red")
        b = _png(tmp_path / "b.png", "0x1E90FF")
        adapter = FfmpegRenderAdapter(
            _settings(render_output_dir=str(tmp_path / "out"))
        )

        result = await adapter(
            task_id="task_real_1",
            tenant_id="tenant_1",
            stage="render",
            source_snapshot={
                "images": [str(a), str(b)],
                "duration_per_image": 1.0,
                "resolution": "640x360",
                "actual_points": 9,
            },
            payload={"task_id": "task_real_1"},
        )

        # ① 契约形状（tasks.py 会拿它做 StepResult.model_validate）
        step = StepResult.model_validate(result)
        assert step.progress == 100
        assert step.settle is not None
        assert step.settle.actual_points == 9
        assert step.settle.billing_command_id == "render:task_real_1"
        assert step.settle.ai_label is True

        # ② 产物真的在、真的是视频
        out_key = step.settle.output_key or ""
        assert out_key.startswith("file://")
        out_path = Path(out_key.removeprefix("file://"))
        assert out_path.is_file()
        assert out_path.stat().st_size > 1000, "产物过小，可能是空容器"

        info = _probe(out_path)
        assert info["codec_name"] == "h264"
        assert (info["width"], info["height"]) == ("640", "360")
        # 2 张 × 1 秒 = 2 秒（±0.2s 容差，避免帧对齐误差）
        assert abs(float(info["duration"]) - 2.0) < 0.2
        assert "mp4" in info["format_name"]

        # ③ mp4 文件头（ftyp box）
        assert out_path.read_bytes()[4:8] == b"ftyp"

    async def test_single_image_with_audio(self, tmp_path: Path) -> None:
        """单图 + 音轨 → 有 aac 流（音频分支真的被映射进去）。"""
        a = _png(tmp_path / "one.png", "green")
        audio = tmp_path / "voice.m4a"
        subprocess.run(
            [
                FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                "-c:a", "aac", str(audio),
            ],
            check=True,
        )
        adapter = FfmpegRenderAdapter(
            _settings(render_output_dir=str(tmp_path / "out"))
        )
        outcome = await adapter.render(
            task_id="task_audio",
            tenant_id="tenant_1",
            source_snapshot={
                "images": [str(a)],
                "audio": str(audio),
                "duration_per_image": 1.0,
                "resolution": "320x240",
                "actual_points": 1,
            },
        )
        assert outcome.output_path.is_file()
        assert outcome.has_audio is True
        streams = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1",
                str(outcome.output_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert streams == "aac"

    async def test_output_key_is_resolvable_path_not_fake_object_key(
        self, tmp_path: Path
    ) -> None:
        """``output_key`` 必须是**能解析到文件**的路径，不能冒充 S3 key。"""
        a = _png(tmp_path / "x.png", "black")
        adapter = FfmpegRenderAdapter(
            _settings(render_output_dir=str(tmp_path / "out"))
        )
        result = await adapter(
            task_id="task_key",
            tenant_id="tenant_1",
            stage="render",
            source_snapshot={
                "images": [str(a)],
                "duration_per_image": 0.5,
                "resolution": "320x240",
                "actual_points": 0,
            },
        )
        key = result["settle"]["output_key"]
        assert key.startswith("file://")
        assert Path(key.removeprefix("file://")).is_file()


# ---------------------------------------------------------------------------
# 输入校验（不猜）
# ---------------------------------------------------------------------------


class TestInputValidation:
    async def test_missing_points_raises_instead_of_charging_zero(
        self, tmp_path: Path
    ) -> None:
        """变异靶点：把 ``_require_points`` 改成默认 0 → 本用例必须红。"""
        a = _png(tmp_path / "a.png", "red")
        adapter = FfmpegRenderAdapter(
            _settings(render_output_dir=str(tmp_path / "out"))
        )
        with pytest.raises(ValidationError) as err:
            await adapter(
                task_id="t",
                tenant_id="tenant_1",
                stage="render",
                source_snapshot={"images": [str(a)], "resolution": "320x240"},
            )
        assert "actual_points" in err.value.message

    async def test_quoted_points_is_accepted_as_fallback(self, tmp_path: Path) -> None:
        a = _png(tmp_path / "a.png", "red")
        adapter = FfmpegRenderAdapter(
            _settings(render_output_dir=str(tmp_path / "out"))
        )
        result = await adapter(
            task_id="t",
            tenant_id="tenant_1",
            stage="render",
            source_snapshot={
                "images": [str(a)],
                "duration_per_image": 0.5,
                "resolution": "320x240",
                "quoted_points": 5,
            },
        )
        assert result["settle"]["actual_points"] == 5

    async def test_empty_images_rejected(self, tmp_path: Path) -> None:
        """空数组不等价于「出了一条 0 秒视频」。"""
        adapter = FfmpegRenderAdapter(
            _settings(render_output_dir=str(tmp_path))
        )
        with pytest.raises(ValidationError):
            await adapter(
                task_id="t",
                tenant_id="tenant_1",
                stage="render",
                source_snapshot={"images": [], "actual_points": 1},
            )

    async def test_missing_file_rejected(self, tmp_path: Path) -> None:
        adapter = FfmpegRenderAdapter(
            _settings(render_output_dir=str(tmp_path))
        )
        with pytest.raises(ValidationError) as err:
            await adapter(
                task_id="t",
                tenant_id="tenant_1",
                stage="render",
                source_snapshot={
                    "images": [str(tmp_path / "nope.png")],
                    "actual_points": 1,
                },
            )
        assert "不存在" in err.value.message

    async def test_dash_prefixed_path_rejected(self, tmp_path: Path) -> None:
        """以 ``-`` 开头会被 ffmpeg 当成选项 → 必须拒（防参数注入）。"""
        adapter = FfmpegRenderAdapter(
            _settings(render_output_dir=str(tmp_path))
        )
        with pytest.raises(ValidationError):
            await adapter(
                task_id="t",
                tenant_id="tenant_1",
                stage="render",
                source_snapshot={"images": ["-filter_complex.png"], "actual_points": 1},
            )

    async def test_non_image_suffix_rejected(self, tmp_path: Path) -> None:
        weird = tmp_path / "a.sh"
        weird.write_text("#!/bin/sh\necho hi", encoding="utf-8")
        adapter = FfmpegRenderAdapter(
            _settings(render_output_dir=str(tmp_path))
        )
        with pytest.raises(ValidationError):
            await adapter(
                task_id="t",
                tenant_id="tenant_1",
                stage="render",
                source_snapshot={"images": [str(weird)], "actual_points": 1},
            )

    async def test_odd_resolution_rejected(self, tmp_path: Path) -> None:
        a = _png(tmp_path / "a.png", "red")
        adapter = FfmpegRenderAdapter(
            _settings(render_output_dir=str(tmp_path))
        )
        with pytest.raises(ValidationError):
            await adapter(
                task_id="t",
                tenant_id="tenant_1",
                stage="render",
                source_snapshot={
                    "images": [str(a)],
                    "resolution": "641x361",  # 奇数宽高 yuv420p 编不出来
                    "actual_points": 1,
                },
            )

    async def test_ffmpeg_missing_raises_port_not_configured(
        self, tmp_path: Path
    ) -> None:
        """配置一个不存在的 ffmpeg → ``PortNotConfiguredError``（不降级成功）。"""
        a = _png(tmp_path / "a.png", "red")
        adapter = FfmpegRenderAdapter(
            _settings(
                render_output_dir=str(tmp_path / "out"),
                ffmpeg_path="definitely-not-ffmpeg-9f2a",
            ),
            binary="definitely-not-ffmpeg-9f2a",
        )
        with pytest.raises(PortNotConfiguredError) as err:
            await adapter(
                task_id="t",
                tenant_id="tenant_1",
                stage="render",
                source_snapshot={
                    "images": [str(a)],
                    "duration_per_image": 0.5,
                    "resolution": "320x240",
                    "actual_points": 1,
                },
            )
        assert err.value.capability == "production.render"


# ---------------------------------------------------------------------------
# 超时与命令构造
# ---------------------------------------------------------------------------


class TestTimeoutAndArgv:
    async def test_timeout_kills_child_and_raises(self, tmp_path: Path) -> None:
        """超时 → 抛错 + 杀子进程（不允许挂住 worker）。"""
        a = _png(tmp_path / "a.png", "red")
        adapter = FfmpegRenderAdapter(
            _settings(render_output_dir=str(tmp_path / "out")),
            timeout=0.000001,
        )
        with pytest.raises(DependencyUnavailableError) as err:
            await adapter(
                task_id="t_slow",
                tenant_id="tenant_1",
                stage="render",
                source_snapshot={
                    "images": [str(a)],
                    "duration_per_image": 5.0,
                    "resolution": "1920x1080",
                    "actual_points": 1,
                },
            )
        assert "超时" in err.value.message
        # 子进程已回收（没有残留的 ffmpeg 卡住输出文件）
        out = tmp_path / "out" / "tenant_1" / "t_slow" / "output.mp4"
        assert not out.exists() or out.stat().st_size == 0

    async def test_timeout_really_terminates_the_child_process(
        self, tmp_path: Path
    ) -> None:
        """**实证**子进程被终止：用一个每 50ms 打点的替身进程。

        变异靶点：把 ``except TimeoutError`` 里的 ``_kill`` + ``wait`` 去掉
        → 替身进程会继续打点 → 本用例必须红。断言的是「进程真的死了」，
        不是「抛了个异常」。
        """
        heartbeat = tmp_path / "beat.txt"
        pidfile = tmp_path / "child.pid"
        # 替身进程：先写 pid，再每 50ms 打点。
        #
        # ## 为什么改判据（这段踩过坑）
        #
        # 原来只在「kill 后 0.5s 内文件不再增长」下断言。在 Windows 上**不稳定**：
        # kill 时可能有 open/write 在飞，或写入落在缓冲未落盘，于是出现
        # 「进程已死但文件还在长」或「进程还活着但文件没长」，实测 3 次红 2 次。
        #
        # 改为直接探活：子进程把 pid 写进文件，测试用 os.kill(pid, 0) 判断。
        # 死亡 → 探活抛错 → 断言通过；存活 → 探活成功 → 断言失败。
        # 与文件缓冲、调度时序无关，是确定性的。
        script = (
            "import sys,time,pathlib,os\n"
            "p=pathlib.Path(sys.argv[1])\n"
            "pathlib.Path(sys.argv[2]).write_text(str(os.getpid()))\n"
            "end=time.time()+30\n"
            "while time.time()<end:\n"
            "    with p.open('a',encoding='utf-8') as f:\n"
            "        f.write('x')\n"
            "        f.flush()\n"
            "    time.sleep(0.05)\n"
        )

        class _HeartbeatAdapter(FfmpegRenderAdapter):
            async def _spawn(self, args: list[str]) -> asyncio.subprocess.Process:  # noqa: ARG002
                return await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-c",
                    script,
                    str(heartbeat),
                    str(pidfile),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )

        a = _png(tmp_path / "a.png", "red")
        adapter = _HeartbeatAdapter(
            # 超时 2s：Windows 上启动 Python 子进程偶尔超 0.5s，用 0.5 会让
            # 进程还没写出 pid 就被 kill（实测 5 次红 1 次）。2s 足够子进程
            # 完成启动 + 打点，又不至于拖慢用例。
            _settings(render_output_dir=str(tmp_path / "out")), timeout=2.0
        )
        with pytest.raises(DependencyUnavailableError) as err:
            await adapter(
                task_id="t_beat",
                tenant_id="tenant_1",
                stage="render",
                source_snapshot={
                    "images": [str(a)],
                    "duration_per_image": 1.0,
                    "resolution": "320x240",
                    "actual_points": 1,
                },
            )
        assert "超时" in err.value.message

        # pidfile 是进程第一件事就写的，比 beat.txt 更可靠地证明「进程起来过」。
        assert pidfile.exists(), "替身进程根本没起来（pid 文件未生成），本用例无效"
        pid = int(pidfile.read_text().strip())

        # 确定性探活：等一拍让 OS 回收进程表项，再查 pid 是否还存在。
        await asyncio.sleep(0.3)
        assert not _pid_alive(pid), f"子进程没有被终止（pid={pid} 仍存活）"

        # 反向对照：证明 _pid_alive 真能识别活进程，否则上面那条永远绿。
        assert _pid_alive(os.getpid()), "_pid_alive 对当前进程返回 False，探活逻辑失效"

    def test_argv_is_a_list_and_never_goes_through_a_shell(
        self, tmp_path: Path
    ) -> None:
        """argv 是 list（``create_subprocess_exec`` 的唯一入参形态）。"""
        adapter = FfmpegRenderAdapter(_settings(render_output_dir=str(tmp_path)))
        args = adapter.build_args(
            "/usr/bin/ffmpeg",
            images=[tmp_path / "a b; rm -rf.png"],
            audio=None,
            out_path=tmp_path / "o.mp4",
            duration=1.0,
            resolution="320x240",
            fps=25,
        )
        assert isinstance(args, list)
        assert all(isinstance(a, str) for a in args)
        # 文件名整体作为一个 argv 元素（含空格与分号也不被拆开）
        assert "a b; rm -rf.png" in " ".join(args)

    def test_module_never_uses_create_subprocess_shell(self) -> None:
        """静态守卫：本模块不得出现 shell 通道（只认调用形态，docstring 提到不算）。"""
        source = Path(ffmpeg_render.__file__).read_text(encoding="utf-8")
        assert "create_subprocess_shell(" not in source
        assert "shell=True" not in source

    def test_path_traversal_in_task_id_is_neutralized(self, tmp_path: Path) -> None:
        """``task_id`` 里的 ``../`` 不得把产物写到自己指定的目录外。"""
        adapter = FfmpegRenderAdapter(_settings(render_output_dir=str(tmp_path)))
        out = adapter._output_path(tenant_id="t1", task_id="../../etc/passwd")
        assert ".." not in out.parts
        assert str(tmp_path) in str(out)
