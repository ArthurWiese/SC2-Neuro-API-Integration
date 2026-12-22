from __future__ import annotations

import asyncio
import tempfile
import threading
import wave
from pathlib import Path
from typing import Any


class PiperTTSRuntimeMixin:
    def _initialize_tts_runtime(self) -> None:
        self.voice_path: str | None = None
        self.voice_volume: float = 1.0
        self.voice_speed: float = 1.0
        self._tts_model_path: Path | None = None
        self._tts_voice: Any | None = None
        self._tts_voice_lock = threading.Lock()
        self._tts_warmup_task: asyncio.Task[None] | None = None
        self._chat_message_tts_task: asyncio.Task[None] | None = None
        self._tts_cuda_warning_logged = False

    def _validate_tts_voice_path(self, voice_path: str) -> tuple[Path | None, str | None]:
        path_value = voice_path.strip().strip('"').strip("'")
        if not path_value:
            return None, "Error: voice_path cannot be empty."

        selected_path = Path(path_value)
        if selected_path.name.casefold().endswith(".onnx.json"):
            model_path = selected_path.with_suffix("")
            config_path = selected_path
        elif selected_path.suffix.casefold() == ".onnx":
            model_path = selected_path
            config_path = Path(f"{model_path}.json")
        else:
            return None, "Error: voice_path must point to a .onnx model or .onnx.json configuration file."

        if not model_path.is_file():
            return None, f"Error: TTS voice model not found: {model_path}"
        if not config_path.is_file():
            return None, f"Error: TTS voice configuration not found: {config_path}"

        return model_path.resolve(), None

    async def _configure_tts_voice_path(self, voice_path: str) -> str | None:
        model_path, error = self._validate_tts_voice_path(voice_path)
        if error is not None:
            return error
        if model_path is None:
            return "Error: TTS voice model is invalid."

        await self._stop_chat_message_tts()
        await self._wait_for_tts_warmup()
        with self._tts_voice_lock:
            self.voice_path = str(model_path)
            self._tts_model_path = model_path
            self._tts_voice = None
        self._schedule_tts_warmup()

        return None

    def _schedule_tts_warmup(self) -> None:
        if (
            not self.is_windows
            or self.voice_path is None
            or self._tts_model_path is None
            or (self._tts_warmup_task is not None and not self._tts_warmup_task.done())
        ):
            return

        self._tts_warmup_task = asyncio.create_task(
            self._warmup_tts_voice(),
            name="neuro-chat-message-tts-warmup",
        )

    async def _wait_for_tts_warmup(self) -> None:
        task = self._tts_warmup_task
        if task is not None and task is not asyncio.current_task():
            await task

    async def _warmup_tts_voice(self) -> None:
        wav_path: Path | None = None
        current_task = asyncio.current_task()
        try:
            with tempfile.NamedTemporaryFile(
                prefix="sc2_neuro_tts_warmup_",
                suffix=".wav",
                delete=False,
            ) as wav_file:
                wav_path = Path(wav_file.name)

            providers, cuda_error = await asyncio.to_thread(
                self._synthesize_chat_message,
                "Warm up.",
                wav_path,
                threading.Event(),
                self.voice_volume,
                self.voice_speed,
            )
            self._warn_if_tts_using_cpu(providers, cuda_error)
        except (ImportError, OSError, RuntimeError, TypeError, ValueError, wave.Error) as exc:
            self.print_line(f"Piper TTS warm-up failed: {exc}", 0)
        finally:
            if wav_path is not None:
                try:
                    wav_path.unlink(missing_ok=True)
                except OSError as exc:
                    self.print_line(f"Could not remove temporary TTS warm-up audio: {exc}", 0)
            if self._tts_warmup_task is current_task:
                self._tts_warmup_task = None

    async def _start_chat_message_tts(self, text: object) -> None:
        await self._stop_chat_message_tts()

        if not isinstance(text, str) or not text.strip():
            return
        if self.voice_path is None or self._tts_model_path is None:
            return
        if not self.is_windows:
            self.print_line("Chat message TTS is supported only on Windows.", 0)
            return

        _, error = self._validate_tts_voice_path(self.voice_path)
        if error is not None:
            self.print_line(
                error,
                0,
            )
            return

        await self._wait_for_tts_warmup()
        self._chat_message_tts_task = asyncio.create_task(
            self._synthesize_and_play_chat_message(text.strip()),
            name="neuro-chat-message-tts",
        )

    async def _stop_chat_message_tts(self) -> None:
        task = self._chat_message_tts_task
        self._chat_message_tts_task = None

        try:
            self._stop_chat_message_audio()
        finally:
            if task is not None and task is not asyncio.current_task() and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    def _stop_chat_message_audio(self) -> None:
        if not self.is_windows:
            return

        import winsound

        winsound.PlaySound(None, 0)

    async def _synthesize_and_play_chat_message(self, text: str) -> None:
        wav_path: Path | None = None
        synthesis_cancelled = threading.Event()
        synthesis_task: asyncio.Task[tuple[list[str], str | None]] | None = None
        playback_started = False
        voice_volume = self.voice_volume
        voice_speed = self.voice_speed

        try:
            with tempfile.NamedTemporaryFile(
                prefix="sc2_neuro_tts_",
                suffix=".wav",
                delete=False,
            ) as wav_file:
                wav_path = Path(wav_file.name)

            synthesis_task = asyncio.create_task(
                asyncio.to_thread(
                    self._synthesize_chat_message,
                    text,
                    wav_path,
                    synthesis_cancelled,
                    voice_volume,
                    voice_speed,
                )
            )
            providers, cuda_error = await asyncio.shield(synthesis_task)

            self._warn_if_tts_using_cpu(providers, cuda_error)

            with wave.open(str(wav_path), "rb") as wav_file:
                duration = wav_file.getnframes() / wav_file.getframerate()
            if duration <= 0:
                raise ValueError("Piper produced an empty audio file.")

            import winsound

            winsound.PlaySound(
                str(wav_path),
                winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
            )
            playback_started = True
            await asyncio.sleep(duration)
        except asyncio.CancelledError:
            synthesis_cancelled.set()
            if synthesis_task is not None and not synthesis_task.done():
                try:
                    await asyncio.shield(synthesis_task)
                except (ImportError, OSError, RuntimeError, TypeError, ValueError, wave.Error) as exc:
                    self.print_line(f"Cancelled Piper synthesis failed: {exc}", 0)
            raise
        except (ImportError, OSError, RuntimeError, TypeError, ValueError, wave.Error) as exc:
            self.print_line(f"Chat message TTS failed: {exc}", 0)
        finally:
            if playback_started:
                self._stop_chat_message_audio()
            if wav_path is not None:
                try:
                    wav_path.unlink(missing_ok=True)
                except OSError as exc:
                    self.print_line(f"Could not remove temporary TTS audio file: {exc}", 0)
            if self._chat_message_tts_task is asyncio.current_task():
                self._chat_message_tts_task = None

    def _warn_if_tts_using_cpu(self, providers: list[str], cuda_error: str | None) -> None:
        if "CUDAExecutionProvider" in providers or self._tts_cuda_warning_logged:
            return

        reason = cuda_error or "ONNX Runtime did not activate its CUDA provider."
        self.print_line(f"Piper TTS is using the CPU because CUDA is unavailable: {reason}", 0)
        self._tts_cuda_warning_logged = True

    def _synthesize_chat_message(
        self,
        text: str,
        wav_path: Path,
        synthesis_cancelled: threading.Event,
        voice_volume: float,
        voice_speed: float,
    ) -> tuple[list[str], str | None]:
        from piper_tts import PiperVoice, SynthesisConfig

        model_path = self._tts_model_path
        if model_path is None:
            raise RuntimeError("No TTS voice model has been configured.")

        cuda_error: str | None = None
        try:
            with self._tts_voice_lock:
                if self._tts_voice is None:
                    try:
                        import onnxruntime

                        preload_dlls = getattr(onnxruntime, "preload_dlls", None)
                        if preload_dlls is not None:
                            preload_dlls(directory="")
                        self._tts_voice = PiperVoice.load(model_path, use_cuda=True)
                    except (OSError, RuntimeError, ValueError) as exc:
                        cuda_error = str(exc)
                        self._tts_voice = PiperVoice.load(model_path, use_cuda=False)

                if synthesis_cancelled.is_set():
                    return [], cuda_error

                with wave.open(str(wav_path), "wb") as wav_file:
                    self._tts_voice.synthesize_wav(
                        text,
                        wav_file,
                        syn_config=SynthesisConfig(
                            length_scale=voice_speed,
                            volume=voice_volume,
                        ),
                    )

                return self._tts_voice.session.get_providers(), cuda_error
        finally:
            if synthesis_cancelled.is_set():
                wav_path.unlink(missing_ok=True)
