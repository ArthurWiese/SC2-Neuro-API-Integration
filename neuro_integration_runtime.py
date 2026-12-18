from __future__ import annotations

import asyncio
from collections import deque
import json
import re
import sqlite3
import time
import webbrowser
from pathlib import Path
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
from typing import Any, Callable, TYPE_CHECKING
from urllib.parse import urlparse

import aiohttp
import xml.etree.ElementTree as ET
import psutil

from ocr_runtime import OCRRuntimeMixin
from tts_runtime import PiperTTSRuntimeMixin

from bank_file_io import (
    BankFileEventHandler,
    clear_force_action_group,
    parse_bank_file,
    write_bank_values,
    clear_game_context_flags,
)

if TYPE_CHECKING:
    from SC2_integration import TerminalApp


class NeuroIntegrationRuntimeMixin(OCRRuntimeMixin, PiperTTSRuntimeMixin):
    def _runtime_init(self) -> None:
        self._neuro_builder = getattr(self, "_neuro_builder", None)
        if self._neuro_builder is None:
            from message_builder import NeuroAPIMessageBuilder

            self._neuro_builder = NeuroAPIMessageBuilder(game_title="StarCraft 2")

        self.integration_running: bool = False
        self._integration_task: asyncio.Task | None = None
        self._initialize_ocr_runtime()
        self._initialize_tts_runtime()
        self._integration_stop_event: asyncio.Event | None = None
        self._neuro_session: aiohttp.ClientSession | None = None
        self._neuro_ws: aiohttp.ClientWebSocketResponse | None = None
        self._neuro_listener_task: asyncio.Task | None = None
        self._voice_transcript_monitor_task: asyncio.Task | None = None
        self._bank_monitor_task: asyncio.Task | None = None
        self._auto_act_task: asyncio.Task | None = None
        self._backup_bank_monitor_task: asyncio.Task | None = None
        self._ability_bank_monitor_task: asyncio.Task | None = None
        self._command_mode_active: bool = False
        self._awaiting_neuro_response: bool = False
        self._pending_non_silent_context_ids: dict[int, float] = {}
        self._non_silent_context_send_id: int = 0
        self._auto_act_wakeup_event: asyncio.Event = asyncio.Event()
        self._auto_act_last_reset_time: float = 0.0
        self._sc2_watchdog_task: asyncio.Task | None = None
        self._game_state_active_watchdog_task: asyncio.Task | None = None
        self._action_queue_worker_task: asyncio.Task | None = None
        self._bank_file_path: Path | None = None
        self._bank_watcher_observer: Any | None = None
        self._bank_change_queue: asyncio.Queue[str] | None = None
        self._bank_natural_event_counter: int = 0
        self._backup_bank_id: int | None = None
        self._last_backup_bank_id: int | None = None
        self._last_active_changed_bank_contents: bytes | None = None
        self._last_parsed_bank_data: dict[str, dict[str, Any]] = {}
        self._integration_startup: bool = True
        self._in_mission: bool | None = None
        self._game_is_paused: bool = False
        self._game_is_blocking: bool = False
        self._game_state_active_value: int = 0
        self._last_game_state_active_value: int = 0
        self._game_state_active_last_changed_time: float = 0.0
        self._game_state_active_timeout_handled_value: int | None = None
        self._integration_write_window: float = 0.1
        self._command_mode_action_unregister_pending: bool = False
        self._command_mode_action_unregister_task: asyncio.Task[None] | None = None
        self._has_written: bool = True
        self._last_parsed_context: dict[str, Any] = {}
        self._active_force_groups: list[dict[tuple[list[str], str, str, bool, str]]] = []
        self._active_actions: dict[str, dict[str, Any]] = {}
        self._action_queue: deque[dict[str, Any]] = deque()
        self._action_queue_condition: asyncio.Condition = asyncio.Condition()
        self._action_queue_blocked_until: float = 0.0
        self._bank_write_lock: asyncio.Lock | None = None
        self._session_id: str | None = None
        self._character_id: str = "neuro"
        self._display_name: str = "Neuro-sama"


    async def _start_integration(self) -> list[str]:
        if self.integration_running:
            return ["Integration is already running."]

        if not self.banks_path:
            return ["Error: banks_path is not set. Use banks_path <path> first."]

        if not self.neuro_url:
            return ["Error: neuro_url is not set. Use neuro_url <websocket server url> first."]

        parsed = urlparse(self.neuro_url)
        if parsed.scheme not in {"ws", "wss"} or not parsed.netloc:
            return ["Error: neuro_url is invalid. Use neuro_url <websocket server url> to set a valid URL."]

        self._integration_stop_event = asyncio.Event()
        self._bank_write_lock = asyncio.Lock()
        self._action_queue_blocked_until = 0.0
        self._schedule_tts_warmup()
        self._integration_task = asyncio.create_task(self._integration_worker(), name="neuro-integration-worker")
        self.integration_running = True

        return ["Integration started. Running bootstrap in background."]

    async def _stop_integration(self) -> list[str]:
        if not self.integration_running:
            return ["Integration is not running."]

        if self._integration_stop_event is not None:
            self._integration_stop_event.set()

        if self._integration_task is not None:
            self._integration_task.cancel()
            try:
                await self._integration_task
            except asyncio.CancelledError:
                pass

        await self._cleanup_integration_runtime()
        self.integration_running = False

        return ["Integration stopped."]

    async def _integration_worker(self) -> None:
        try:
            await self._connect_neuro_websocket()
            await self._send_neuro_startup()

            if self.is_windows:
                self._set_ocr_capture_regions(self.ocr_regions)
                self._ocr_capture_task = asyncio.create_task(
                    self._capture_ocr_crops(),
                    name="ocr-screen-capture",
                )
                if self.ocr_regions is None:
                    self.print_line("OCR screen regions are not configured; screen crop capture is disabled.", 1)
                elif self.tesseract_path is None:
                    self.print_line(
                        f"Capturing configured OCR screen regions every 0.2 seconds to "
                        f"{Path(__file__).resolve().parent / 'ocr_crops'}.\n"
                        "OCR text forwarding is disabled; set tesseract_path to enable it.",
                        1,
                    )
                else:
                    self.print_line(
                        f"Reading configured OCR screen regions every 0.2 seconds and saving "
                        f"raw and processed crops to {Path(__file__).resolve().parent / 'ocr_crops'}.",
                        1,
                    )
            elif self.ocr_regions is None:
                self.print_line("OCR screen regions are not configured; screen crop capture is disabled.", 1)
            else:
                self.print_line("OCR screen crop capture is supported only on Windows.", 0)

            if self.transcript_db_path is not None:
                self.print_line("Handy transcript database is set. Sending voice transcripts as context to Neuro.", 1)
            self._voice_transcript_monitor_task = asyncio.create_task(self._monitor_voice_transcripts(),name="voice-transcript-monitor")

            self._bank_file_path = await self._wait_for_integration_bank_file()

            # Monitor the backup folder to rename them (unqiue id for the game to load the correct backup)
            self._backup_bank_monitor_task = asyncio.create_task(self._monitor_backup_bank(), name="backup-bank-monitor")

            # Monitor the bank file for changes
            self._bank_monitor_task = asyncio.create_task(self._monitor_bank_changes(), name="bank-monitor")

            # Start the auto act task that will send a non-silent context to Neuro if no action has been sent for a while
            self._auto_act_task = asyncio.create_task(self._auto_act(), name="auto_act")

            # Monitor the ability bank file
            self._ability_bank_monitor_task = asyncio.create_task(self._monitor_ability_bank(), name="ability-bank-monitor")

            # Start SC2 process watchdog that will deactivate bank flags if SC2 exits
            self._sc2_watchdog_task = asyncio.create_task(self._monitor_sc2_process(), name="sc2-watchdog")

            # Is the game paused or not active check
            self._game_state_active_watchdog_task = asyncio.create_task(self._monitor_game_state_active_timeout(), name="game-state-active-watchdog")

            # Write received actions to bank file
            self._action_queue_worker_task = asyncio.create_task(self._process_action_queue(), name="action-queue-worker")
            
            self.print_line("Integration bootstrap complete.", 1)

            while self._integration_stop_event is not None and not self._integration_stop_event.is_set():
                if not self._neuro_connection_is_healthy():
                    recovered = await self._recover_neuro_websocket()
                    if not recovered:
                        await asyncio.sleep(2.0)
                        continue

                await asyncio.sleep(0.25)
        except asyncio.CancelledError:
            raise
        except (aiohttp.ClientError, TimeoutError, OSError, RuntimeError, ValueError, ET.ParseError) as exc:
            self.print_line(f"Integration error: {exc}", 0)
            await self._cleanup_integration_runtime()
            self.integration_running = False

    async def _connect_neuro_websocket(self) -> None:
        if self.neuro_url is None:
            raise RuntimeError("Neuro URL is not configured")

        self.print_line(f"Connecting to Neuro websocket at {self.neuro_url}...", 1)

        timeout = aiohttp.ClientTimeout(total=15)
        session = aiohttp.ClientSession(timeout=timeout)
        try:
            ws = await session.ws_connect(self.neuro_url)
        except Exception:
            await session.close()
            raise

        self._neuro_session = session
        self._neuro_ws = ws
        self._wake_auto_act_task()
        self.print_line("Connected to Neuro websocket.", 1)

        self._neuro_listener_task = asyncio.create_task(self._listen_neuro_messages(), name="neuro-listener")

    def _neuro_connection_is_healthy(self) -> bool:
        if self._neuro_ws is None or getattr(self._neuro_ws, "closed", False):
            return False
        if self._neuro_listener_task is None or self._neuro_listener_task.done():
            return False
        return True

    async def _recover_neuro_websocket(self) -> bool:
        if self._integration_stop_event is not None and self._integration_stop_event.is_set():
            return False

        self.print_line("Neuro websocket disconnected; attempting reconnection...", 1)
        await self._close_neuro_connection()

        backoff_seconds = 1.0
        for _attempt in range(4):
            if self._integration_stop_event is not None and self._integration_stop_event.is_set():
                return False

            try:
                await self._connect_neuro_websocket()
                await self._send_neuro_startup()
                self.print_line("Neuro websocket reconnected successfully.", 1)
                await self._handle_neuro_reregister_all_command()
                self._integration_startup = True    # Receive startup context again after reconnection
                return True
            except (aiohttp.ClientError, OSError, TimeoutError, RuntimeError, ValueError) as exc:
                self.print_line(f"Neuro reconnect attempt failed: {exc}", 0)
                await self._close_neuro_connection()
                await asyncio.sleep(backoff_seconds)
                backoff_seconds = min(backoff_seconds * 2, 8.0)

        return False

    async def _close_neuro_connection(self) -> None:
        self._wake_auto_act_task()

        if self._neuro_listener_task is not None:
            self._neuro_listener_task.cancel()
            try:
                await self._neuro_listener_task
            except asyncio.CancelledError:
                pass
            self._neuro_listener_task = None

        if self._neuro_ws is not None:
            try:
                await self._neuro_ws.close()
            finally:
                self._neuro_ws = None

        if self._neuro_session is not None:
            try:
                await self._neuro_session.close()
            finally:
                self._neuro_session = None

    async def _capture_ocr_crops(self) -> None:
        loop = asyncio.get_running_loop()
        capture_failed = False
        while True:
            if not self._in_mission or self._game_is_paused or self._command_mode_active:
                if self._command_mode_active:
                    self._reset_ocr_runtime()
                await asyncio.sleep(0.5)
                continue
            regions = self._ocr_capture_regions
            if regions is None:
                await asyncio.sleep(0.5)
                continue

            capture_started = loop.time()
            try:
                await asyncio.to_thread(self._save_ocr_crops, regions)
                if regions is self._ocr_capture_regions and self.tesseract_path is not None:
                    recognized_tokens = await asyncio.to_thread(self._read_ocr_crops, self.tesseract_path)
                    if regions is not self._ocr_capture_regions:
                        await asyncio.sleep(max(0.0, 0.2 - (loop.time() - capture_started)))
                        continue
                    self.print_line(f"OCR recognized tokens: {recognized_tokens}", 3)
                    for index, tokens in enumerate(recognized_tokens):
                        if regions is not self._ocr_capture_regions:
                            break
                        text = self._stable_ocr_prefix(index, tokens)
                        if text is None:
                            continue
                        new_text = self._filter_ocr_text(index, text)
                        if new_text is not None:
                            self._wake_auto_act_task()
                            await self._send_neuro_context(new_text, silent=True)
                if capture_failed:
                    self.print_line("OCR screen capture recovered.", 1)
                    capture_failed = False
            except (OSError, RuntimeError, ValueError) as exc:
                if not capture_failed:
                    self.print_line(f"OCR screen capture failed: {exc}", 0)
                    capture_failed = True

            await asyncio.sleep(max(0.0, 0.2 - (loop.time() - capture_started)))

    async def _wait_for_integration_bank_file(self) -> Path:
        if self.banks_path is None:
            raise RuntimeError("banks_path is not configured")

        bank_file = Path(self.banks_path) / "NeuroIntegration.SC2Bank"
        self.print_line(f"Waiting for bank file at {bank_file}", 1)
        last_reminder_time = asyncio.get_running_loop().time()
        reminder_interval_seconds = 60.0
    
        while True:
            if self._integration_stop_event is not None and self._integration_stop_event.is_set():
                raise asyncio.CancelledError()
            if bank_file.exists() and bank_file.is_file():
                self.print_line("Found 'NeuroIntegration.SC2Bank' bank file", 1)
                await asyncio.sleep(0.5)  # Small delay to ensure file is fully written before processing
                return bank_file
            current_time = asyncio.get_running_loop().time()
            if (current_time - last_reminder_time) >= reminder_interval_seconds:
                self.print_line(f"Waiting for bank file at {bank_file}", 1)
                last_reminder_time = current_time
            await asyncio.sleep(0.5)

    async def _monitor_voice_transcripts(self) -> None:
        voice_transcript = ""
        last_transcript_id: int | None = None

        def read_latest_transcript(database_path: Path) -> tuple[int, str] | None:
            if not database_path.exists() or not database_path.is_file():
                return None

            connection = sqlite3.connect(database_path, timeout=1.0)
            try:
                row = connection.execute(
                    "SELECT id, transcription_text "
                    "FROM transcription_history ORDER BY id DESC LIMIT 1"
                ).fetchone()
            finally:
                connection.close()

            if row is None:
                return None
            return int(row[0]), "" if row[1] is None else str(row[1])

        loop = asyncio.get_running_loop()
        database_changed = asyncio.Event()
        database_path = None
        observer = None

        class TranscriptDatabaseEventHandler(FileSystemEventHandler):
            def __init__(self, watched_database_path: Path) -> None:
                self.watched_database_path = watched_database_path

            def _notify_if_database(self, event: Any) -> None:
                if getattr(event, "is_directory", False):
                    return

                paths = [
                    getattr(event, "src_path", ""),
                    getattr(event, "dest_path", ""),
                ]
                if not any(path and Path(path) == self.watched_database_path for path in paths):
                    return

                try:
                    loop.call_soon_threadsafe(database_changed.set)
                except RuntimeError:
                    pass

            def on_created(self, event: Any) -> None:
                self._notify_if_database(event)

            def on_modified(self, event: Any) -> None:
                self._notify_if_database(event)

            def on_moved(self, event: Any) -> None:
                self._notify_if_database(event)

        try:
            while self._integration_stop_event is not None and not self._integration_stop_event.is_set():
                configured_path = self.transcript_db_path
                updated_database_path = Path(configured_path) if configured_path else None
                if updated_database_path != database_path:
                    if observer is not None:
                        observer.stop()
                        observer.join(timeout=2.0)
                        observer = None

                    database_path = updated_database_path
                    last_transcript_id = None
                    database_changed.clear()

                    if database_path is not None:
                        try:
                            latest_transcript = read_latest_transcript(database_path)
                            if latest_transcript is not None:
                                last_transcript_id, voice_transcript = latest_transcript
                        except (OSError, sqlite3.Error, ValueError) as exc:
                            self.print_line(f"Could not read voice transcript database: {exc}", 0)

                        if database_path.parent.is_dir():
                            new_observer = Observer()
                            try:
                                new_observer.schedule(
                                    TranscriptDatabaseEventHandler(database_path),
                                    str(database_path.parent),
                                    recursive=False,
                                )
                                new_observer.start()
                                observer = new_observer
                                self.print_line("Voice transcript database watcher started.", 2)
                            except (OSError, RuntimeError) as exc:
                                self.print_line(f"Could not watch voice transcript database: {exc}", 0)
                                if new_observer.is_alive():
                                    new_observer.stop()
                                    new_observer.join(timeout=2.0)

                try:
                    await asyncio.wait_for(database_changed.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    pass
                database_changed.clear()

                if database_path is None:
                    continue

                try:
                    latest_transcript = read_latest_transcript(database_path)
                except (OSError, sqlite3.Error, ValueError) as exc:
                    self.print_line(f"Could not read voice transcript database: {exc}", 0)
                    continue

                if latest_transcript is None:
                    continue

                transcript_id, voice_transcript = latest_transcript
                if last_transcript_id is not None and transcript_id <= last_transcript_id:
                    continue

                last_transcript_id = transcript_id
                if voice_transcript:
                    await self._send_neuro_context(f"Player says: '{voice_transcript}'", silent=False)
        except asyncio.CancelledError:
            raise
        finally:
            if observer is not None:
                observer.stop()
                observer.join(timeout=2.0)
    

    async def _monitor_backup_bank(self) -> None:
        expected_backup_number = 0
        id_to_use = 0
        while self._integration_stop_event is not None and not self._integration_stop_event.is_set():
            try:
                if self.banks_path is None or self._last_backup_bank_id is None:
                    await asyncio.sleep(0.1)
                    continue

                backup_folder = Path(self.banks_path) / "backup"
                if not backup_folder.exists() or not backup_folder.is_dir():
                    await asyncio.sleep(0.1)
                    continue
                
                # Game will save backup with id highest_backup_id + 1
                highest_backup_number = self._find_highest_backup_number(backup_folder, expected_backup_number)
                if highest_backup_number == 0:
                    expected_backup_number = highest_backup_number
                else:
                    expected_backup_number = highest_backup_number + 1
                backup_file = backup_folder / f"NeuroIntegration_backup_{expected_backup_number}.SC2Bank"
                if not backup_file.exists() or not backup_file.is_file():
                    await asyncio.sleep(0.1)
                    continue

                await asyncio.sleep(0.1)  # Wait for the game to finish writing the backup file

                try:
                    bank_data = parse_bank_file(backup_file)
                except (OSError, ET.ParseError) as exc:
                    self.print_line(f"Backup bank file is missing or corrupted after creation: {exc}", 2)
                    bank_data = {}

                game_state = bank_data.get("game_state")
                if not isinstance(game_state, dict):
                    try:
                        # Fallback that hopefully works
                        self.print_line(f"Invalid game state in backup bank file: {backup_file}", 2)
                        backup_file.write_bytes(self._last_active_changed_bank_contents)
                        current_loop_time = asyncio.get_running_loop().time()
                        if current_loop_time - self._game_state_active_last_changed_time < self._integration_write_window:
                            # Game hasn't saved the latest backup id yet
                            id_to_use = self._last_backup_bank_id if self._last_backup_bank_id is not None else 1
                        else:
                            id_to_use = self._backup_bank_id if self._backup_bank_id is not None else 1
                    except OSError as exc:
                        self.print_line(f"Failed to restore backup bank from the last active-change bank: {exc}", 0)
                        await asyncio.sleep(0.1)
                        continue
                else:
                    id_to_use = game_state.get("backup_bank_id")

                new_backup_name = backup_folder / f"NeuroIntegration_backup_{id_to_use}.SC2Bank"
                try:
                    backup_file.rename(new_backup_name)
                    self.print_line(f"Renamed backup bank file to {new_backup_name.name}.", 2)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    self.print_line(f"Failed to rename backup bank file: {exc}", 0)
                
                await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.print_line(f"Backup bank monitor error: {exc}", 0)
                await asyncio.sleep(0.1)

    def _find_highest_backup_number(self, backup_folder: Path, expected_backup_number: int ) -> int:
        highest_backup_number = 0
        prefix = "NeuroIntegration_backup_"
        suffix = ".SC2Bank"

        for candidate_path in backup_folder.iterdir():
            if not candidate_path.is_file():
                continue

            filename = candidate_path.name
            if not filename.startswith(prefix) or not filename.endswith(suffix):
                continue

            number_text = filename[len(prefix):-len(suffix)]
            if not number_text.isdigit():
                continue

            highest_backup_number = max(highest_backup_number, int(number_text))
        
        if expected_backup_number != 0 and highest_backup_number == expected_backup_number:
            return highest_backup_number - 1
        
        return highest_backup_number

    async def _monitor_ability_bank(self) -> None:
        '''Disable sending silent context to Neuro when Command Mode is active'''
        while self._integration_stop_event is not None and not self._integration_stop_event.is_set():
            try:
                if self.banks_path is None:
                    await asyncio.sleep(0.1)
                    continue

                ability_bank_file = Path(self.banks_path) / "NeuroIntegrationAbilities.SC2Bank"
                if ability_bank_file.exists() and ability_bank_file.is_file():
                    bank_data = parse_bank_file(ability_bank_file)
                    if "game_state_campaign" in bank_data:
                        game_state_campaign = bank_data.get("game_state_campaign", {})
                        command_mode = game_state_campaign.get("command_mode", False)
                        if command_mode and not self._command_mode_active:
                            self._command_mode_active = True
                            self._wake_auto_act_task()
                            self.print_line("Command Mode is active.", 2)
                            self._request_command_mode_action_unregistration()
                        else:
                            if self._command_mode_active and not command_mode:
                                self._command_mode_active = False
                                self._wake_auto_act_task()
                                self.print_line("Command Mode is no longer active.", 2)
                                self._request_command_mode_action_unregistration()
                if self._in_mission:
                    await asyncio.sleep(0.5)
                else:
                    await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                break
            except (FileNotFoundError, ET.ParseError, OSError) as exc:
                self.print_line(f"Ability bank monitor error: {exc}", 0)
                await asyncio.sleep(0.1)

    def _request_command_mode_action_unregistration(self) -> None:
        self._cancel_pending_command_mode_action_unregistration()
        if not self._active_actions or self._in_mission is not True:
            return

        self._command_mode_action_unregister_pending = True
        active_changed_time = self._game_state_active_last_changed_time
        loop = asyncio.get_running_loop()
        if active_changed_time != 0.0 and loop.time() < active_changed_time + self._integration_write_window:
            self._schedule_command_mode_action_unregistration()

    def _schedule_command_mode_action_unregistration(self) -> None:
        if not self._command_mode_action_unregister_pending:
            return
        if not self._active_actions or self._in_mission is not True:
            self._cancel_pending_command_mode_action_unregistration()
            return

        active_changed_time = self._game_state_active_last_changed_time
        if active_changed_time == 0.0:
            return

        task = self._command_mode_action_unregister_task
        if task is not None and not task.done():
            task.cancel()
        self._command_mode_action_unregister_task = asyncio.create_task(
            self._unregister_active_actions_at_write_window_end(
                active_changed_time,
                self._in_mission,
            ),
            name="command-mode-action-unregister",
        )

    async def _unregister_active_actions_at_write_window_end(
        self,
        active_changed_time: float,
        mission_state: bool,
    ) -> None:
        current_task = asyncio.current_task()
        try:
            deadline = active_changed_time + self._integration_write_window
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining > 0:
                await asyncio.sleep(remaining)

            if self._command_mode_action_unregister_task is not current_task:
                return
            if (
                not self._command_mode_action_unregister_pending
                or not self._active_actions
                or self._in_mission is not mission_state
            ):
                self._command_mode_action_unregister_pending = False
                return

            self._command_mode_action_unregister_pending = False
            self._command_mode_action_unregister_task = None
            await self._unregister_all_active_actions()
        except asyncio.CancelledError:
            raise
        except (aiohttp.ClientError, OSError, RuntimeError, ValueError) as exc:
            self.print_line(f"Failed to unregister active actions after Command Mode changed: {exc}", 0)
        finally:
            if self._command_mode_action_unregister_task is current_task:
                self._command_mode_action_unregister_task = None

    def _cancel_pending_command_mode_action_unregistration(self) -> None:
        self._command_mode_action_unregister_pending = False
        task = self._command_mode_action_unregister_task
        self._command_mode_action_unregister_task = None
        if task is not None and not task.done():
            task.cancel()

    async def _monitor_bank_changes(self) -> None:
        if self.banks_path is None or self._bank_file_path is None:
            raise RuntimeError("banks_path or bank file path is not configured")

        self._bank_change_queue = asyncio.Queue(maxsize=1)
        handler = BankFileEventHandler(self, self._bank_file_path.name)
        observer = Observer()
        observer.schedule(handler, str(Path(self.banks_path)), recursive=False)
        observer.start()
        self._bank_watcher_observer = observer
        self.print_line("Bank watcher started.", 2)

        synthetic_enqueue_used = False
        last_natural_event_counter = self._bank_natural_event_counter

        try:
            while self._integration_stop_event is not None and not self._integration_stop_event.is_set():
                # A real watchdog event resets synthetic idle enqueue behavior.
                if self._bank_natural_event_counter != last_natural_event_counter:
                    last_natural_event_counter = self._bank_natural_event_counter
                    synthetic_enqueue_used = False

                if self._bank_change_queue is None:
                    self.print_line("Bank change queue is not initialised.", 0)
                    await asyncio.sleep(0.25)
                    continue

                try:
                    changed_path = await asyncio.wait_for(self._bank_change_queue.get(), timeout=0.25)
                except asyncio.TimeoutError:
                    if (
                        not synthetic_enqueue_used
                        and self._bank_file_path is not None
                        and self._bank_change_queue is not None
                    ):
                        try:
                            self._bank_change_queue.put_nowait(str(self._bank_file_path))
                            synthetic_enqueue_used = True
                        except asyncio.QueueFull:
                            pass
                    continue

                if self._bank_file_path is None:
                    continue

                if Path(changed_path).name.lower() != self._bank_file_path.name.lower():
                    continue

                try:
                    await self._handle_bank_file_updated()
                except (OSError, ET.ParseError, RuntimeError, ValueError) as exc:
                    self.print_line(f"Bank update handling error: {exc}", 0)

        finally:
            if self._bank_watcher_observer is not None:
                self._bank_watcher_observer.stop()
                self._bank_watcher_observer.join(timeout=2.0)
                self._bank_watcher_observer = None
            self._bank_change_queue = None

    def _notify_bank_file_changed(self, src_path: str) -> None:
        """Called from the watchdog thread when a matching filesystem event occurs.
        This schedules a put into the async queue.
        """
        loop = None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = self._event_loop
        if loop is None:
            return

        def _put():
            if self._bank_change_queue is not None:
                self._bank_natural_event_counter += 1
                try:
                    self._bank_change_queue.put_nowait(src_path)
                except asyncio.QueueFull:
                    pass

        try:
            loop.call_soon_threadsafe(_put)
        except Exception:
            pass

    async def _handle_bank_file_updated(self) -> None:
        in_mission_init = False

        if self._bank_file_path is None or not self._bank_file_path.exists():
            self._clear_game_state_active_watchdog_state()
            await self._cleanup_communication()
            return

        try:
            bank_data = parse_bank_file(self._bank_file_path)
        except FileNotFoundError:
            self.print_line("Bank file was deleted; clearing active actions and action queue.", 0)
            self._clear_game_state_active_watchdog_state()
            await self._cleanup_communication()
            return
        except ET.ParseError:
            self.print_line("Bank parse failed on file change; retrying on the next change event.", 3)
            return
        
        game_state = bank_data.get("game_state", {})

        if not bank_data or "game_state" not in bank_data:
            self.print_line("Bank file is empty or incomplete.", 2)
            # Game probably entered intermission if the bank file is empty or incomplete
            if self._in_mission:
                self._in_mission = False
                await self._cleanup_communication()
                await self._send_neuro_context("The mission has ended; game cannot process commands until the next mission starts.")
            return

        if bank_data == self._last_parsed_bank_data:
            return
        self.print_line("Bank file updated; parsed bank data: " + str(bank_data), 3)

        self._last_parsed_bank_data = bank_data

        new_in_mission = game_state.get("in_mission", False)

        if new_in_mission:
            active_changed = self._record_game_state_active_value(game_state.get("active", 0))
            if active_changed:
                await asyncio.sleep(0.02)
                self._schedule_command_mode_action_unregistration()
                # Notify action queue worker that a new active value was recorded
                # This opens a 0.09s processing window for the next queued action
                await self._notify_action_queue_state_changed()
                try:
                    self._last_active_changed_bank_contents = self._bank_file_path.read_bytes()
                except OSError as exc:
                    self.print_line(f"Could not cache the bank file for backup recovery: {exc}", 0)
                # Update unique backup bank id (game stores 32-bit signed integers)
                backup_bank_id = int(time.time() * 1000) % 2147483647
                if backup_bank_id <= 0:
                    backup_bank_id = 1
                update = {"game_state": {"backup_bank_id": backup_bank_id}}
                await self._run_serialised_bank_write(lambda: write_bank_values(self._bank_file_path, update))
                # Game might not have saved the backup bank id yet, last one also needs to be stored
                self._last_backup_bank_id = self._backup_bank_id
                self._backup_bank_id = backup_bank_id
                if self._game_is_paused:
                    self._game_is_paused = False
                    await self._send_neuro_context("Game is now unpaused.")
                self._has_written = False
            else:
                self._has_written = True
        else:
            self._clear_game_state_active_watchdog_state()
            await self._cleanup_communication()

        if self._in_mission and not new_in_mission or self._in_mission is None and not new_in_mission:
            self._in_mission = False
            if self._last_game_state_active_value == 0:
                return
            await self._send_neuro_context("The mission has ended; game cannot process commands until the next mission starts.")
            return
        elif not self._in_mission and new_in_mission or self._in_mission is None and new_in_mission:
            if self._last_game_state_active_value == 0:
                return  # Only send enter mission context if game is not paused when starting the integration
            self._cancel_pending_command_mode_action_unregistration()
            self._in_mission = True
            in_mission_init = True
            self._reset_auto_act_timer()
            await self._send_neuro_context("Entered mission; game can now process commands.")

        new_is_blocking = game_state.get("is_blocking", False)

        if self._game_is_blocking and not new_is_blocking:
            self._game_is_blocking = False
            if self._in_mission:
                await self._send_neuro_context("Game is no longer blocking commands.")
        elif not self._game_is_blocking and new_is_blocking or self._game_is_blocking is None and new_is_blocking:
            self._game_is_blocking = True
            await self._send_neuro_context("Game is blocking action commands. " \
                                            "Commands will get added to a queue to be processed when the game unblocks.")
        elif self._game_is_blocking is None:
            self._game_is_blocking = new_is_blocking
        await self._notify_action_queue_state_changed()

        if not self._in_mission:
            self._integration_startup = False
            return  # If not in mission, don't bother writing to bank file
        
        skip = await self._skip_if_unsafe_bank_write_window()
        if skip:
            return

        game_context = bank_data.get("game_context", {})
        possible_actions = bank_data.get("possible_actions", {})
        force_action = bank_data.get("force_action", {})

        if self._integration_startup:
            self._integration_startup = False
            update = {"game_state": {"web_address": ""}}
            await self._run_serialised_bank_write(lambda: write_bank_values(self._bank_file_path, update))
            game_state["web_address"] = ""
            await self._run_serialised_bank_write(lambda: clear_game_context_flags(self._bank_file_path))
            game_context = {}
            await self._startup_context()

        if in_mission_init:
            await self._init_mission_display_name()

        await self._clear_queue(game_state)

        await self._open_web_address(game_state)

        await self._update_game_context(game_context)

        await self._sync_possible_actions(possible_actions)
    
        await self._process_force_action(force_action)
    
        # await asyncio.sleep(0.05) # This delay does not seem to be necessary

    async def _skip_if_unsafe_bank_write_window(self) -> bool:
        elapsed_seconds = asyncio.get_running_loop().time() - self._game_state_active_last_changed_time
        if elapsed_seconds < (self._integration_write_window - 0.01) and not self._has_written:
            # Can write to file
            return False
        # Out of write window
        return True
    
    async def _startup_context(self) -> None:
        update = {"game_state": {"startup_context": True}}
        self.print_line("Requesting game context because of first time connection or reconnection", 2)
        await self._run_serialised_bank_write(lambda: write_bank_values(self._bank_file_path, update))
    
    async def _init_mission_display_name(self) -> None:
        update = {"game_state": {"display_name": self._display_name}}
        self.print_line(f"Setting display name in bank file to '{self._display_name}'", 2)
        await self._run_serialised_bank_write(lambda: write_bank_values(self._bank_file_path, update))
    
    async def _clear_queue(self, game_state: dict[str, Any]) -> None:
        clear_queue = game_state.get("clear_queue", False)
        if clear_queue:
            if len(self._action_queue) != 0:
                action_summary = ""
                for queued_action in self._action_queue:
                    action_summary += self._format_action_command_for_context(queued_action)
                self.print_line(f"Clearing action queue due to game request. Queued actions: {self._action_queue}", 2)
                await self._send_neuro_context(f"Clearing action queue due to game request. Actions that will not be processed: {action_summary}")
                self._action_queue.clear()
                await self._notify_action_queue_state_changed()
            update = {"game_state": {"clear_queue": False}}
            await self._run_serialised_bank_write(lambda: write_bank_values(self._bank_file_path, update))

    def _format_action_command_for_context(self, action_command: dict[str, Any]) -> str:
        action_name = action_command.get("name")
        action_args = action_command.get("args")

        if action_args:
            arguments: list[str] = []
            for argument_name in sorted(action_args):
                argument_value = action_args[argument_name]
                arguments.append(f"{argument_value}")
            return f"{action_name} with argument/s: {', '.join(arguments)}. "
        else:
            return f"{action_name}"

    async def _open_web_address(self, game_state: dict[str, Any]) -> None:
        web_address = game_state.get("web_address", "")
        if not web_address.strip():
            return

        update = {"game_state": {"web_address": ""}}
        await self._run_serialised_bank_write(lambda: write_bank_values(self._bank_file_path, update))

        valid_address = True
        web_address = web_address.strip()
        try:
            parsed_address = urlparse(web_address)
            if (
                parsed_address.scheme not in {"http", "https"}
                or not parsed_address.hostname
                or any(character.isspace() for character in parsed_address.netloc)
            ):
                self.print_line(f"Invalid web address in bank file: {web_address}", 0)
                valid_address = False
            parsed_address.port
        except ValueError:
            self.print_line(f"Invalid web address in bank file: {web_address}", 0)
            valid_address = False

        if valid_address:
            self.print_line(f"Opening web address in browser: {web_address}", 2)
            webbrowser.open(web_address)

    async def _update_game_context(self, game_context: dict[str, Any]) -> None:
        if not isinstance(game_context, dict) or self._bank_file_path is None:
            return
        
        # Should work without this check. In some situations you want to give the exact same context multiple times
        #
        # if game_context == self._last_parsed_context:
        #     return
        # self.print_line("Last parsed game context: " + str(self._last_parsed_context), 3)
        # self.print_line("Game context updated; parsed game context: " + str(game_context), 3)
        # self._last_parsed_context = game_context

        contexts: list[str] = []
        silent = True
        for key, value in game_context.items():
            if not isinstance(key, str):
                continue
            if key.endswith("_new") and value:
                base = key[:-4]
                contexts.append(game_context.get(base, base))
                if not game_context.get(f"{base}_silent"):
                    silent = False
        
        try:
            await self._run_serialised_bank_write(lambda: clear_game_context_flags(self._bank_file_path))
        except Exception:
            self.print_line("Failed to clear game_context flags in bank file after sending.", 0)

        if contexts:
            try:
                message = "\n".join(contexts)
                await self._send_neuro_context(message, silent=silent, block_if_commandmode_active=False)
                # Commandmode context blocking is implemented on the game side. Some actions may rely on silent context instead of their description so the game can make exceptions for them
            except Exception as exc:
                self.print_line(f"Failed to send game context to {self._display_name}: {exc}", 0)

    async def _sync_possible_actions(self, possible_actions_section: dict[str, Any]) -> None:
        extracted_actions = await self._extract_actions(possible_actions_section)
        latest_actions = {action["name"]: action for action in extracted_actions}

        current_names = set(self._active_actions.keys())
        latest_names = set(latest_actions.keys())

        new_names = sorted(latest_names - current_names)
        missing_names = sorted(current_names - latest_names)
        changed_names = sorted(name for name in latest_names & current_names if self._active_actions.get(name) != latest_actions[name])

        if missing_names:
            await self._unregister_actions(missing_names)

        names_to_register = new_names + [name for name in changed_names if name not in new_names]
        if names_to_register:
            await self._send_neuro_register_actions([latest_actions[name] for name in names_to_register])
            for name in names_to_register:
                self._active_actions[name] = latest_actions[name]

        # Keep the local cache aligned even if the action did not need re-registration.
        for name in latest_names & current_names:
            self._active_actions[name] = latest_actions[name]

    async def _extract_actions(self, possible_actions: dict[str, Any]) -> list[dict[str, Any]]:
        action_names: set[str] = set()
        for key in possible_actions:
            if key.endswith("_active"):
                action_names.add(key[:-7])

        actions: list[dict[str, Any]] = []
        for action_name in sorted(action_names):
            active_value = possible_actions.get(f"{action_name}_active")
            if not active_value:
                continue

            uses_raw = possible_actions.get(f"{action_name}_uses")
            try:
                uses = int(uses_raw)
            except (TypeError, ValueError):
                self.print_line(f"Invalid uses value for active action '{action_name}': {uses_raw!r}", 0)
                continue

            if uses == 0:
                if action_name in self._active_actions:
                    self.print_line(f"Active action '{action_name}' has 0 uses; removing it from active actions.", 2)
                continue

            desc_uses = ""
            if uses == 1:
                desc_uses = "; This action can only be used once."
            elif uses > 1:
                desc_uses = f"; This action can be used {uses} times."

            description = self._extract_action_description(possible_actions.get(f"{action_name}_description"), action_name) + desc_uses
            schema = self._build_action_schema(action_name, possible_actions)

            action_data: dict[str, Any] = {
                "name": action_name,
                "description": description,
                "uses": uses,
            }
            if schema:
                action_data["schema"] = schema
            
            # Active action gets updated
            if action_name in self._active_actions and self._active_actions[action_name] != action_data:
                self.print_line(f"Active action '{action_name}' has changed. Old data: {self._active_actions[action_name]}, new data: {action_data}", 2)
                await self._unregister_actions([action_name])

                # The unregister action could get to Neuro after the registration
                await asyncio.sleep(0.05)

            actions.append(action_data)

        return actions

    def _extract_action_description(self, raw_value: Any, action_name: str) -> str:
        if isinstance(raw_value, str) and raw_value.strip():
            return raw_value.strip()
        if raw_value is not None:
            return str(raw_value)
        return f"Available game action: {action_name}"

    def _build_action_schema(self, action_name: str, possible_actions: dict[str, Any]) -> dict[str, Any]:
        argument_entries: list[tuple[int, str]] = []
        prefix = f"{action_name}_arg_"
        include_optional_message = not self._command_mode_active and action_name != "chat_message"

        for key, value in possible_actions.items():
            if not key.startswith(prefix):
                continue
            suffix = key[len(prefix):]
            if not suffix.isdigit():
                continue
            if not isinstance(value, str):
                continue
            argument_entries.append((int(suffix), value.strip()))

        if not argument_entries and not include_optional_message:
            return {}

        argument_entries.sort(key=lambda item: item[0])
        properties: dict[str, Any] = {}
        required: list[str] = []

        for index, expected_type in argument_entries:
            argument_name = f"arg_{index}"
            properties[argument_name] = self._json_schema_for_bank_type(expected_type)
            required.append(argument_name)

        if include_optional_message:
            properties["optional_message"] = {"type": "string"}

        return {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        }

    def _json_schema_for_bank_type(self, expected_type: str) -> dict[str, Any]:
        type_raw = expected_type.strip()
        normalised = type_raw.lower()

        range_match = re.fullmatch(r"(integer|int|float|fixed|number|decimal|real)\((.+?)\,(.+?)\)", type_raw, re.IGNORECASE)
        if range_match is not None:
            type_name = range_match.group(1)
            lower_raw = range_match.group(2).strip()
            upper_raw = range_match.group(3).strip()
            schema_type = "integer" if type_name.lower() in {"integer", "int"} else "number"

            schema: dict[str, Any] = {"type": schema_type}
            if not lower_raw or not upper_raw:  # This should not be possible
                self.print_line(f"No lower or upper bound specified for ranged type in action argument expected type: {expected_type!r}. Range constraints will be ignored.", 0)
                return schema
            if not bool(re.fullmatch(r"^-?\d+(\.\d+)?$", lower_raw)) or not bool(re.fullmatch(r"^-?\d+(\.\d+)?$", upper_raw)):
                self.print_line(f"Invalid bounds specified for ranged type in action argument expected type: {expected_type!r}. Range constraints will be ignored.", 0)
                return schema
            lower = float(lower_raw) if schema_type == "number" else int(lower_raw)
            upper = float(upper_raw) if schema_type == "number" else int(upper_raw)
            if lower > upper:
                self.print_line(f"Lower bound is greater than upper bound for ranged type in action argument expected type: {expected_type!r}. Range constraints will be ignored.", 0)
                return schema
            schema["minimum"] = lower
            schema["maximum"] = upper
            return schema

        enum_match = re.fullmatch(r"string\((.+?)\)", type_raw, re.IGNORECASE)
        if enum_match is not None:
            options = [option.strip() for option in enum_match.group(1).split(",") if option.strip()]
            if options:
                return {"type": "string", "enum": options}
            else:
                self.print_line(f"No valid options specified for enum type in action argument expected type: {expected_type!r}. Enum constraints will be ignored.", 0)
                return {"type": "string"}

        pattern_match = re.fullmatch(r"string(?:/pattern|/regex)=(.+)", type_raw, re.IGNORECASE)
        if pattern_match is not None:
            return {"type": "string", "pattern": pattern_match.group(1).strip()}

        if normalised in {"string", "str", "text"}:
            return {"type": "string"}
        if normalised in {"int", "integer"}:
            return {"type": "integer"}
        if normalised in {"float", "fixed", "number", "decimal", "real"}:
            return {"type": "number"}
        if normalised in {"bool", "boolean", "flag"}:
            return {"type": "boolean"}
        
        self.print_line(f"Unrecognised expected type for action argument: {expected_type!r}. Defaulting to string.", 0)
        return {"type": "string"}
    
    async def _send_neuro_startup(self) -> None:
        if self._neuro_ws is None:
            raise RuntimeError("Neuro websocket is not connected")

        startup_payload = self._neuro_builder.startup()
        await self._neuro_ws.send_str(json.dumps(startup_payload))
        self.print_line(f"Integration -> {self._display_name}: Startup command.", 2)

    async def _send_neuro_context(self, message: str, silent: bool = True, block_if_commandmode_active: bool = True) -> None:
        if message is None:
            return
        if block_if_commandmode_active and self._command_mode_active and silent:
            return
        if self._neuro_ws is None:
            raise RuntimeError("Neuro websocket is not connected")
        payload = self._neuro_builder.context(message=message, silent=silent)
        context_send_id: int | None = None
        if not silent:
            self._non_silent_context_send_id += 1
            context_send_id = self._non_silent_context_send_id
            self._pending_non_silent_context_ids[context_send_id] = asyncio.get_running_loop().time()
            self._awaiting_neuro_response = True
            self._wake_auto_act_task()
        sent = False
        try:
            await self._neuro_ws.send_str(json.dumps(payload))
            sent = True
        finally:
            if context_send_id is not None and not sent:
                self._pending_non_silent_context_ids.pop(context_send_id, None)
                self._awaiting_neuro_response = bool(self._pending_non_silent_context_ids)
                self._wake_auto_act_task()
        self.print_line(f"Integration -> {self._display_name}: Context command.", 2)
        self.print_line(f"Context message: {message}", 2)

    def _wake_auto_act_task(self) -> None:
        self._auto_act_wakeup_event.set()

    def _reset_auto_act_timer(self) -> None:
        self._auto_act_last_reset_time = asyncio.get_running_loop().time()
        self._wake_auto_act_task()

    def _auto_act_conditions_met(self) -> bool:
        return (
            self._neuro_ws is not None
            and not getattr(self._neuro_ws, "closed", False)
            and not self._command_mode_active
            and self._in_mission is True
            and not self._game_is_paused
            and not self._game_is_blocking
            and bool(self._active_actions)
            and not self._active_force_groups
            and len(self._action_queue) <= 1
            and (
                self._last_ocr_valid_text_time is None
                or time.monotonic() - self._last_ocr_valid_text_time >= 2.0
            )
        )

    async def _auto_act(self) -> None:
        loop = asyncio.get_running_loop()
        current_interval = self.auto_act_time
        if self._auto_act_last_reset_time == 0.0:
            self._auto_act_last_reset_time = loop.time()

        try:
            while self._integration_stop_event is not None and not self._integration_stop_event.is_set():
                interval = self.auto_act_time
                if interval != current_interval:
                    current_interval = interval
                    self._auto_act_last_reset_time = loop.time()

                self._auto_act_wakeup_event.clear()
                if self._awaiting_neuro_response:
                    latest_context_sent_at = max(
                        self._pending_non_silent_context_ids.values(),
                        default=loop.time(),
                    )
                    response_timeout = latest_context_sent_at + (2 * interval) - loop.time()
                    if response_timeout <= 0:
                        self._pending_non_silent_context_ids.clear()
                        self._awaiting_neuro_response = False
                        self._auto_act_last_reset_time = loop.time() - interval
                        continue
                    try:
                        await asyncio.wait_for(self._auto_act_wakeup_event.wait(), timeout=response_timeout)
                    except asyncio.TimeoutError:
                        pass
                    continue

                if interval <= 0:
                    await self._auto_act_wakeup_event.wait()
                    continue

                if not self._auto_act_conditions_met():
                    if self._last_ocr_valid_text_time is not None:
                        ocr_quiet_period_remaining = (
                            self._last_ocr_valid_text_time + 2.0 - time.monotonic()
                        )
                        if ocr_quiet_period_remaining > 0:
                            try:
                                await asyncio.wait_for(
                                    self._auto_act_wakeup_event.wait(),
                                    timeout=ocr_quiet_period_remaining,
                                )
                            except asyncio.TimeoutError:
                                pass
                            continue
                    await self._auto_act_wakeup_event.wait()
                    continue

                remaining = interval - (loop.time() - self._auto_act_last_reset_time)
                if remaining > 0:
                    try:
                        await asyncio.wait_for(self._auto_act_wakeup_event.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        pass
                    continue

                try:
                    await self._send_neuro_context("Perform an action", silent=False)
                except (aiohttp.ClientError, OSError, RuntimeError) as exc:
                    self.print_line(f"Auto act task error: {exc}", 0)
                    await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            raise
            
    async def _send_neuro_register_actions(self, actions: list[dict[str, Any]]) -> None:
        if self._neuro_ws is None:
            raise RuntimeError("Neuro websocket is not connected")
        sanitized_actions: list[dict[str, Any]] = []
        for action in actions:
            sanitized_action = dict(action)
            sanitized_action.pop("uses", None)
            sanitized_actions.append(sanitized_action)

        payload = self._neuro_builder.actions_register(actions=sanitized_actions)
        await self._neuro_ws.send_str(json.dumps(payload))
        self.print_line(f"Integration -> {self._display_name}: Register actions command.", 2)
        self.print_line(f"Registered actions: {json.dumps(sanitized_actions)}", 2)

    async def _send_neuro_unregister_actions(self, action_names: list[str]) -> None:
        if self._neuro_ws is None:
            raise RuntimeError("Neuro websocket is not connected")
        payload = self._neuro_builder.actions_unregister(action_names=action_names)
        await self._neuro_ws.send_str(json.dumps(payload))
        self.print_line(f"Integration -> {self._display_name}: Unregister actions command.", 2)
        self.print_line(f"Unregistered actions: {json.dumps(action_names)}", 2)

    async def _unregister_actions(self, action_names: list[str]) -> None:
        await self._send_neuro_unregister_actions(action_names)
        queue_actions_removed = [action for action in self._action_queue if action.get("name") in action_names]
        if queue_actions_removed:
            summary = ""
            for removed in queue_actions_removed:
                summary += self._format_action_command_for_context(removed)
            self.print_line(f"Integration -> {self._display_name}: Removing queued actions due to them being unregistered: {summary}", 2)
            await self._send_neuro_context(f"Removing queued actions due to them being unregistered: {summary}")
            self._action_queue = deque(action for action in self._action_queue if action.get("name") not in action_names)
        for name in action_names:
            self._active_actions.pop(name, None)
        if not self._active_actions:
            self._cancel_pending_command_mode_action_unregistration()

    async def _unregister_all_active_actions(self) -> None:
        self._cancel_pending_command_mode_action_unregistration()
        if not self._active_actions:
            return

        action_names = sorted(self._active_actions)
        await self._unregister_actions(action_names)
        self._active_actions.clear()

    async def _send_neuro_force_actions(
        self,
        query: str,
        action_names: list[str],
        state: str | None = None,
        ephemeral_context: bool = False,
        priority: str = "low",
    ) -> None:
        if self._neuro_ws is None:
            raise RuntimeError("Neuro websocket is not connected")

        payload = self._neuro_builder.actions_force(
            query=query,
            action_names=action_names,
            state=state,
            ephemeral_context=ephemeral_context,
            priority=priority,
        )
        await self._neuro_ws.send_str(json.dumps(payload))
        self.print_line(f"Integration -> {self._display_name}: Force actions command.", 2)
        self.print_line(
            f"Force actions: query={query!r}, state={state!r}, ephemeral_context={ephemeral_context}, priority={priority!r}, actions={json.dumps(action_names)}",
            2,
        )

    async def _send_neuro_action_result(self, action_id: str, success: bool, message: str | None = None) -> None:
        if self._neuro_ws is None:
            raise RuntimeError("Neuro websocket is not connected")
        payload = self._neuro_builder.action_result(action_id=action_id, success=success, message=message)
        await self._neuro_ws.send_str(json.dumps(payload))


    async def _process_force_action(self, force_action_section: dict[str, Any]) -> None:
        if not isinstance(force_action_section, dict):
            return

        force_groups: list[dict[tuple[list[str], str, str, bool, str]]] = []

        for key, query_value in force_action_section.items():
            if not isinstance(key, str) or not key.endswith("_query"):
                continue

            group_key = key[:-6]
            action_names_raw = force_action_section.get(f"{group_key}_actions").split(",")
            action_names = [name.strip() for name in action_names_raw]
            action_names = sorted(list(set(action_names)))

            if any(action_name not in self._active_actions for action_name in action_names):
                self.print_line(f"One or more action names in received force action are not in the list of active actions; removing force action. \nActive actions: {sorted(self._active_actions)}. Force action actions: {action_names}", 0)
                await self._run_serialised_bank_write(lambda: clear_force_action_group(self._bank_file_path, group_key=group_key))
                continue

            state_value = force_action_section.get(f"{group_key}_state")
            ephemeral_value = force_action_section.get(f"{group_key}_ephemeral_context")
            priority_value = force_action_section.get(f"{group_key}_priority")

            priority = priority_value.strip().lower()
            if priority not in {"low", "medium", "high", "critical"}:
                self.print_line(f"Invalid priority in received force action {group_key}: {priority}, using default 'low'", 0)
                update = {"force_action": {f"{group_key}_priority": "low"}}
                try:
                    await self._run_serialised_bank_write(lambda: write_bank_values(self._bank_file_path, update))
                except Exception:
                    self.print_line(f"Failed to write default priority value to bank file for {group_key}: {priority}", 0)
                priority = "low"

            force_groups.append({group_key: (action_names, query_value, state_value, ephemeral_value, priority)})

        if not force_groups:
            return
        self.print_line(f"Received force action groups: {force_groups}", 3)
        self.print_line(f"Current active force action groups: {self._active_force_groups}", 3)

        # The only active force action is already sent to Neuro
        if self._active_force_groups and [self._active_force_groups[0].keys()] == [group.keys() for group in force_groups]:
            # Neuro probably doesn't support updating force actions
            # if self._active_force_groups[0].values() != force_groups[0].values():
            #     updated_force_group = force_groups[0].values()
            #     self.print_line(f"Updating existing active force action group with new values: {updated_force_group}", 2)
            #     try:
            #         await self._send_neuro_force_actions(
            #             query=updated_force_group[1],
            #             action_names=updated_force_group[0],
            #             state=updated_force_group[2],
            #             ephemeral_context=updated_force_group[3],
            #             priority=updated_force_group[4],
            #         )
            #     except Exception as exc:
            #         self.print_line(f"Failed to update active force action group with new values: {exc}", 0)
            #     self._active_force_groups = force_groups
            return

        # For now Neuro can only process one action force at a time, so only send one and ignore the rest
        if self._active_force_groups and self._active_force_groups != force_groups:
            active_force_actions = [action_group[0] for action_group in self._active_force_groups[0].values()][0]
            self.print_line(f"Multiple force actions active at the same time. {self._display_name} needs to use one of: {active_force_actions}; Ignoring the rest for now: {[action_group for action_group in force_groups if action_group.keys() != self._active_force_groups[0].keys()]}", 0)
            return
        
        if not self._active_force_groups and len(force_groups) > 1:
            self.print_line(f"Multiple force actions active at the same time. Sending {force_groups[0]} to {self._display_name} and ignoring the rest for now: {force_groups[1:]}", 0)
            force_groups = [force_groups[0]]

        for action_names, query_value, state_value, ephemeral_value, priority in force_groups[0].values():
            try:
                await self._send_neuro_force_actions(
                    query=query_value,
                    action_names=action_names,
                    state=state_value,
                    ephemeral_context=ephemeral_value,
                    priority=priority,
                )
            except Exception as exc:
                self.print_line(f"Failed to send force actions for {action_names}: {exc}", 0)

        self._active_force_groups = force_groups
    
    async def _listen_neuro_messages(self) -> None:
        if self._neuro_ws is None:
            return

        try:
            async for msg in self._neuro_ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    await self._handle_neuro_text_message(msg.data)
                elif msg.type in {aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED}:
                    self.print_line("Neuro websocket closed.", 1)
                    break
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    self.print_line("Neuro websocket reported an error.", 0)
                    break
        except asyncio.CancelledError:
            pass
        except (aiohttp.ClientError, OSError, RuntimeError) as exc:
            self.print_line(f"Neuro listener error: {exc}", 0)

    async def _handle_neuro_text_message(self, payload_text: str) -> None:
        self._awaiting_neuro_response = False
        self._pending_non_silent_context_ids.clear()
        self._reset_auto_act_timer()
        self.print_line(f"{self._display_name} -> Integration: Received message.", 2)
        self.print_line(f"Message: {payload_text}", 2)

        try:
            payload = json.loads(payload_text)
        except json.JSONDecodeError:
            self.print_line(f"Received invalid JSON from {self._display_name}: {payload_text}", 0)
            return

        if not isinstance(payload, dict):
            self.print_line(f"Received malformed message from {self._display_name}: {payload_text}", 0)
            return

        data = payload.get("data")
        command = payload.get("command")

        if not isinstance(data, dict) and command != "actions/reregister_all":
            self.print_line(f"Received malformed command data from {self._display_name}: {payload_text}", 0)
            return

        match command:
            case "action":
                await self._handle_neuro_action_command(data)
            
            case "actions/reregister_all":
                await self._handle_neuro_reregister_all_command()

            case "startup":
                await self._handle_neuro_startup_command(data)
            
            case _:
                self.print_line(f"Received unknown command from {self._display_name}: {command}", 0)
    
    async def _handle_neuro_startup_command(self, data: dict[str, Any]) -> None:
        session_data: dict[str, Any] = data.get("session")
        self._session_id = str(session_data.get("sessionId") or "").strip()
        self._character_id = str(session_data.get("characterId") or "").strip()
        display_name = str(session_data.get("displayName") or "").strip()
        if not self._session_id or not self._character_id or not display_name:
            self.print_line(f"Received malformed startup command from {self._display_name}: {data}", 0)
            return
        
        self._display_name = display_name

        self.print_line(f"Startup acknowledgement. Session ID: {self._session_id}, Character ID: {self._character_id}, Display Name: {self._display_name}", 2)
        self.print_line(f"Connection identified itself as '{self._display_name}'", 1)

    async def _handle_neuro_reregister_all_command(self) -> None:
        if not self._active_actions:
            self.print_line(f"Received reregister all command from {self._display_name} but there are no active actions to register.", 2)
            return

        await self._send_neuro_register_actions(list(self._active_actions.values()))
        self.print_line(f"Re-registered all {len(self._active_actions)} active action(s) with {self._display_name}.", 2)

    async def _handle_neuro_action_command(self, data: dict[str, Any]) -> None:
        action_id = str(data.get("id") or "").strip()
        action_name = str(data.get("name") or "").strip()
        if not action_id or not action_name:
            self.print_line(f"Received malformed action command from {self._display_name}: {data}", 0)
            return

        if action_name not in self._active_actions:
            self.print_line(f"Received action command {action_name} but it is not in the list of active actions.", 0)
            await self._send_neuro_action_result(action_id, False, f"Unknown action '{action_name}'. Sending all available actions.")
            await self._handle_neuro_reregister_all_command()
            return

        action_definition = self._active_actions[action_name]
        action_args = self._parse_action_arguments(data.get("data"), action_definition.get("schema"))
        if isinstance(action_args, Exception):
            await self._send_neuro_action_result(action_id, False, f"Invalid action arguments: {action_args}. Schema for action '{action_name}' is: {action_definition.get('schema')}.")
            await self._handle_neuro_reregister_all_command()
            return

        await self._send_neuro_action_result(action_id, True)

        await self._enqueue_action_command({"id": action_id, "name": action_name, "args": action_args})
       
        await self._notify_action_queue_state_changed()

    def _parse_action_arguments(self, raw_data: Any, schema: dict[str, Any] | None = None) -> dict[str, Any] | None | Exception:
        if raw_data is None:
            if not schema:
                return None
            if schema.get("required"):
                return ValueError("missing action arguments")
            arguments: dict[str, Any] = {}
        elif isinstance(raw_data, dict):
            arguments = raw_data
        elif isinstance(raw_data, str):
            stripped = raw_data.strip()
            if stripped == "" or stripped.lower() == "null":
                if not schema:
                    return None
                if schema.get("required"):
                    return ValueError("missing action arguments")
                arguments = {}
            else:
                try:
                    decoded = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    return exc
                if not isinstance(decoded, dict):
                    return ValueError("arguments must decode to a JSON object")
                arguments = decoded
        else:
            return ValueError("arguments must be JSON object text")

        if schema is None or not schema:
            return arguments

        validation_error = self._validate_action_arguments(arguments, schema)
        if validation_error is not None:
            return validation_error

        return arguments

    def _validate_action_arguments(self, arguments: dict[str, Any], schema: dict[str, Any]) -> ValueError | None:
        if schema.get("type") != "object":
            return ValueError("action schema must be an object schema")

        required = schema.get("required", [])
        properties = schema.get("properties", {})
        additional_properties = schema.get("additionalProperties", True)

        if not isinstance(required, list) or not isinstance(properties, dict):
            return ValueError("invalid action schema")

        for property_name in required:
            if property_name not in arguments:
                return ValueError(f"missing required argument '{property_name}'")

        if not additional_properties:
            unexpected_arguments = sorted(set(arguments) - set(properties))
            if unexpected_arguments:
                return ValueError(f"unexpected argument(s): {', '.join(unexpected_arguments)}")

        for property_name, property_schema in properties.items():
            if property_name not in arguments:
                continue
            type_error = self._validate_json_schema_value(arguments[property_name], property_schema, property_name)
            if type_error is not None:
                return type_error

        return None

    def _validate_json_schema_value(self, value: Any, schema: Any, property_name: str) -> ValueError | None:
        if not isinstance(schema, dict):
            return ValueError(f"invalid schema for '{property_name}'")

        expected_type = schema.get("type")
        if expected_type == "string":
            if not isinstance(value, str):
                return ValueError(f"argument '{property_name}' must be a string")
            # enum constraint for strings
            enum_values = schema.get("enum")
            if enum_values is not None:
                if not isinstance(enum_values, (list, tuple)) or not all(isinstance(x, str) for x in enum_values):
                    return ValueError(f"invalid enum schema for '{property_name}'")
                if value not in enum_values:
                    return ValueError(f"argument '{property_name}' must be one of: {', '.join(enum_values)}")
            # pattern/regex constraint for strings
            pattern = schema.get("pattern")
            if pattern is not None:
                try:
                    compiled = re.compile(pattern)
                except re.error:
                    self.print_line(f"Invalid regex pattern in schema for '{property_name}': {pattern!r}", 0)
                    return ValueError(f"invalid schema pattern for '{property_name}'")
                if not compiled.fullmatch(value):
                    return ValueError(f"argument '{property_name}' must match pattern: {pattern}")
        elif expected_type == "integer":
            if not isinstance(value, int) or isinstance(value, bool):
                return ValueError(f"argument '{property_name}' must be an integer")
            # enforce numeric bounds if provided
            if "minimum" in schema:
                try:
                    if value < int(schema["minimum"]):
                        return ValueError(f"argument '{property_name}' must be >= {schema['minimum']}")
                except Exception:
                    return ValueError(f"invalid minimum in schema for '{property_name}'")
            if "maximum" in schema:
                try:
                    if value > int(schema["maximum"]):
                        return ValueError(f"argument '{property_name}' must be <= {schema['maximum']}")
                except Exception:
                    return ValueError(f"invalid maximum in schema for '{property_name}'")
        elif expected_type == "number":
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                return ValueError(f"argument '{property_name}' must be a number")
            # enforce numeric bounds if provided
            if "minimum" in schema:
                try:
                    if float(value) < float(schema["minimum"]):
                        return ValueError(f"argument '{property_name}' must be >= {schema['minimum']}")
                except Exception:
                    return ValueError(f"invalid minimum in schema for '{property_name}'")
            if "maximum" in schema:
                try:
                    if float(value) > float(schema["maximum"]):
                        return ValueError(f"argument '{property_name}' must be <= {schema['maximum']}")
                except Exception:
                    return ValueError(f"invalid maximum in schema for '{property_name}'")
        elif expected_type == "boolean":
            if not isinstance(value, bool):
                return ValueError(f"argument '{property_name}' must be a boolean")

        return None

    async def _notify_action_queue_state_changed(self) -> None:
        self._wake_auto_act_task()
        async with self._action_queue_condition:
            self._action_queue_condition.notify_all()

    async def _process_action_queue(self) -> None:
        try:
            while self._integration_stop_event is not None and not self._integration_stop_event.is_set():
                async with self._action_queue_condition:
                    loop = asyncio.get_running_loop()
                    while (
                        self._integration_stop_event is not None
                        and not self._integration_stop_event.is_set()
                        and (
                            not self._action_queue
                            or not self._in_mission
                            or self._game_is_paused
                            or self._game_is_blocking
                            or loop.time() < self._action_queue_blocked_until
                        )
                    ):
                        timeout = None
                        if loop.time() < self._action_queue_blocked_until:
                            timeout = self._action_queue_blocked_until - loop.time()
                        if timeout is None:
                            await self._action_queue_condition.wait()
                        else:
                            try:
                                await asyncio.wait_for(self._action_queue_condition.wait(), timeout=timeout)
                            except asyncio.TimeoutError:
                                pass

                    if self._integration_stop_event is not None and self._integration_stop_event.is_set():
                        break

                    if not self._action_queue:
                        continue

                    # Check if within 0.09s of the last active value change
                    loop = asyncio.get_running_loop()
                    now = loop.time()
                    
                    if (now - self._game_state_active_last_changed_time) > (self._integration_write_window - 0.01):
                        await self._action_queue_condition.wait()
                        continue

                    # Is within the 0.09s window
                    action_command = self._action_queue.popleft()

                await self._notify_action_queue_state_changed()
                await self._execute_queued_action_command(action_command)
                self._action_queue_blocked_until = asyncio.get_running_loop().time() + 1.0 # This should be more than one roundtrip time + waiting for write window to avoid issues (guarantee actions and game have been updated from the last action)
                await self._notify_action_queue_state_changed()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.print_line(f"Action queue worker error: {exc}", 0)

    async def _enqueue_action_command(self, action_command: dict[str, Any]) -> None:
        queue_full = len(self._action_queue) >= 3
        removed_action: dict[str, Any] | None = None
        if queue_full:
            removed_action = self._action_queue.popleft()
            await self._send_neuro_context(f"Action command queue is full. The oldest queued command was removed to make room for a newer command.\nRemoved queued command: {self._format_action_command_for_context(removed_action)}")
        self._action_queue.append(action_command)

    async def _execute_queued_action_command(self, action_command: dict[str, Any]) -> None:
        action_id = str(action_command.get("id") or "").strip()
        action_name = str(action_command.get("name") or "").strip()
        action_args = action_command.get("args")

        if not action_id or not action_name:
            return

        if self._bank_file_path is None:
            self.print_line("Queued action could not be executed because the bank file path is not available.", 0)
            await self._send_neuro_context(f"Queued action could not be executed: {self._format_action_command_for_context(action_command)}.")
            return

        updates: dict[str, dict[str, Any]] = {"do_action": {action_name: True}}
        if isinstance(action_args, dict):
            for argument_name, argument_value in action_args.items():
                if argument_name == "optional_message":
                    if argument_value:
                        updates["do_action"]["chat_message"] = True
                        updates["do_action"]["chat_message_arg_1"] = argument_value
                    continue
                updates["do_action"][f"{action_name}_{argument_name}"] = argument_value

        action_definition = self._active_actions.get(action_name)
        if not isinstance(action_definition, dict):
            self.print_line(f"Queued action '{action_name}' could not be executed because it is no longer active.", 0)
            await self._send_neuro_context(f"Queued action could not be executed: {self._format_action_command_for_context(action_command)}.")
            return

        current_uses = int(action_definition.get("uses"))
        next_uses = -1

        if current_uses > 0:
            next_uses = current_uses - 1
            possible_actions_updates = updates.setdefault("possible_actions", {})
            possible_actions_updates[f"{action_name}_uses"] = next_uses
            if next_uses == 0:
                possible_actions_updates[f"{action_name}_active"] = False

        try:
            await self._run_serialised_bank_write(lambda: write_bank_values(self._bank_file_path, updates))
            # This here is a choice between sending context with the updated uses but not updating the uses count in the description of the action 
            # or unregistering and re-registering the action with the updated uses count in the description
            #
            # Update the local cache of active actions uses count after successful bank write so it will not be recognised as changed and trigger a redundant re-registration
            if next_uses >= 0:
                self._active_actions[action_name]["uses"] = next_uses
            if next_uses == 1:
                await self._send_neuro_context(f"Action '{action_name}' can only be used one more time.")
                self._active_actions[action_name]["description"] = self._active_actions[action_name]["description"].replace(f"; This action can be used {current_uses} times.", "; This action can only be used once.")
            elif next_uses > 1:
                await self._send_neuro_context(f"Action '{action_name}' can be used {next_uses} more times.")
                self._active_actions[action_name]["description"] = self._active_actions[action_name]["description"].replace(f"; This action can be used {current_uses} times.", f"; This action can be used {next_uses} times.")
        except (OSError, ET.ParseError, RuntimeError, ValueError) as exc:
            self.print_line(f"Failed to write queued action request to bank file: {exc}", 0)
            await self._send_neuro_context(f"Queued action could not be executed: {self._format_action_command_for_context(action_command)}.")
            return

        if action_name == "chat_message":
            message_text = action_args.get("arg_1") if isinstance(action_args, dict) else None
            await self._start_chat_message_tts(message_text)
        elif isinstance(action_args, dict):
            comment = action_args.get("optional_message")
            if isinstance(comment, str) and comment.strip():
                await self._start_chat_message_tts(comment)
        
        # Allow new action forces to be sent to Neuro
        if self._active_force_groups and action_name in list(self._active_force_groups[0].values())[0][0]:
            try:
                await self._run_serialised_bank_write(lambda: clear_force_action_group(self._bank_file_path, group_key=list(self._active_force_groups[0].keys())[0]))
            except Exception as exc:
                self.print_line(f"Failed to clear force action group after executing queued action: {exc}", 0)
            finally:
                await asyncio.sleep(0.3)
                self._active_force_groups = []

    def _is_sc2_running_sync(self) -> bool:
        try:
            for p in psutil.process_iter(['name']):
                try:
                    name = (p.info.get('name') or '').lower()
                except Exception:
                    continue
                if name == 'sc2_x64.exe':
                    return True
        except Exception:
            pass
        return False

    async def _monitor_sc2_process(self) -> None:
        """Periodic task that ensures SC2 is running; if not, deactivate bank flags."""
        try:
            deactivated_for_current_outage = False
            while self._integration_stop_event is not None and not self._integration_stop_event.is_set():
                try:
                    running = await asyncio.get_running_loop().run_in_executor(None, self._is_sc2_running_sync)
                    if running:
                        deactivated_for_current_outage = False
                    else:
                        if not deactivated_for_current_outage and self._bank_file_path is not None and self._bank_file_path.exists():
                            try:
                                deactivated_for_current_outage = True
                                self.print_line('SC2 not running — clearing bank file.', 2)
                                await self._cleanup_bank_file()
                            except Exception as exc:
                                self.print_line(f'SC2 watchdog failed to deactivate bank file: {exc}', 0)
                    await asyncio.sleep(5.0)
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    self.print_line(f'SC2 watchdog error: {exc}', 0)
                    await asyncio.sleep(5.0)
        finally:
            pass
    
    def _record_game_state_active_value(self, active_value: int) -> bool:
        loop = asyncio.get_running_loop()
        current_time = loop.time()
        # active_value is default 0 and at start of mission 0. The integration only recognises the game as paused/unpaused if the execution loop has started.
        # (Cutscene at the start of mission doesn't give context "Game is paused/unpaused")
        
        if self._integration_startup is True and active_value <= 1:
            self._integration_startup = False   # Ensure startup context isn't sent when mission starts

        if self._game_state_active_value != active_value and active_value != 0:
            if self._game_state_active_value == 0:  # At least one active value change has occured before integration can write to bank file (Fixes integration starting while mission is running)
                self._last_game_state_active_value = int(0)
                self._game_state_active_value = active_value
                return False
            self._last_game_state_active_value = self._game_state_active_value
            self._game_state_active_value = active_value
            self._game_state_active_last_changed_time = current_time
            self._game_state_active_timeout_handled_value = None
            return True

        return False

    def _clear_game_state_active_watchdog_state(self) -> None:
        self._game_state_active_value = 0
        self._game_state_active_last_changed_time = 0.0
        self._game_state_active_timeout_handled_value = None

    async def _monitor_game_state_active_timeout(self) -> None:
        while self._integration_stop_event is not None and not self._integration_stop_event.is_set():
            try:
                if (
                    self._in_mission is True
                    and self._bank_file_path is not None
                    and self._game_state_active_value != 0
                    and self._game_state_active_last_changed_time != 0.0
                    and self._game_state_active_timeout_handled_value != self._game_state_active_value
                ):
                    elapsed_seconds = asyncio.get_running_loop().time() - self._game_state_active_last_changed_time
                    if elapsed_seconds >= 2.0:
                        try:
                            if not self._game_is_paused:
                                await self._send_neuro_context(
                                    "Game is paused and can't process action commands. Commands will get added to a queue to be processed when the game is unpaused."
                                )
                                self._game_is_paused = True
                                self._game_state_active_timeout_handled_value = self._game_state_active_value
                                await self._notify_action_queue_state_changed()
                                self.print_line("game_state.active value has not changed for 2.0s; game is now paused.", 2)
                        except Exception as exc:
                            self.print_line(f"Failed to pause game after active timeout: {exc}", 0)
                await asyncio.sleep(0.5)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.print_line(f"game_state.active watchdog error: {exc}", 0)
                await asyncio.sleep(0.5)

    async def _run_serialised_bank_write(self, write_operation: Callable[[], None]) -> None:
        if self._bank_write_lock is None:
            write_operation()
            return

        async with self._bank_write_lock:
            write_operation()
    
    async def _cleanup_communication(self) -> None:
        await self._unregister_all_active_actions()
        # Unregistering all active actions will disable force actions
        if self._active_force_groups:
            self._active_force_groups = []
        self._action_queue.clear()
        self._game_is_paused = False
        self._game_is_blocking = False
        self._reset_ocr_runtime()
        self._awaiting_neuro_response = False
        self._pending_non_silent_context_ids.clear()
        self._reset_auto_act_timer()
        await self._notify_action_queue_state_changed()
        await self._stop_chat_message_tts()

    async def _cleanup_bank_file(self) -> None:
        if self._bank_file_path is not None:
            try:
                self._bank_file_path.unlink(missing_ok=True)
                self.print_line("Deleted bank file.", 2)
            except OSError as exc:
                self.print_line(f"Failed to delete empty/incomplete bank file: {exc}", 0)
        await self._cleanup_communication()

    async def _cleanup_integration_runtime(self) -> None:
        self._cancel_pending_command_mode_action_unregistration()
        await self._stop_chat_message_tts()
        await self._wait_for_tts_warmup()

        if self._auto_act_task is not None:
            self._auto_act_task.cancel()
            try:
                await self._auto_act_task
            except asyncio.CancelledError:
                pass
            self._auto_act_task = None

        if self._ocr_capture_task is not None:
            self._ocr_capture_task.cancel()
            try:
                await self._ocr_capture_task
            except asyncio.CancelledError:
                pass
            self._ocr_capture_task = None

        self._set_ocr_capture_regions(None)

        if self._bank_monitor_task is not None:
            self._bank_monitor_task.cancel()
            try:
                await self._bank_monitor_task
            except asyncio.CancelledError:
                pass
            self._bank_monitor_task = None

        if self._voice_transcript_monitor_task is not None:
            self._voice_transcript_monitor_task.cancel()
            try:
                await self._voice_transcript_monitor_task
            except asyncio.CancelledError:
                pass
            self._voice_transcript_monitor_task = None

        if self._backup_bank_monitor_task is not None:
            self._backup_bank_monitor_task.cancel()
            try:
                await self._backup_bank_monitor_task
            except asyncio.CancelledError:
                pass
            self._backup_bank_monitor_task = None

        if self._ability_bank_monitor_task is not None:
            self._ability_bank_monitor_task.cancel()
            try:
                await self._ability_bank_monitor_task
            except asyncio.CancelledError:
                pass
            self._ability_bank_monitor_task = None

        if self._sc2_watchdog_task is not None:
            self._sc2_watchdog_task.cancel()
            try:
                await self._sc2_watchdog_task
            except asyncio.CancelledError:
                pass
            self._sc2_watchdog_task = None

        if self._bank_watcher_observer is not None:
            self._bank_watcher_observer.stop()
            self._bank_watcher_observer.join(timeout=2.0)
            self._bank_watcher_observer = None

        if self._game_state_active_watchdog_task is not None:
            self._game_state_active_watchdog_task.cancel()
            try:
                await self._game_state_active_watchdog_task
            except asyncio.CancelledError:
                pass
            self._game_state_active_watchdog_task = None

        if self._action_queue_worker_task is not None:
            self._action_queue_worker_task.cancel()
            try:
                await self._action_queue_worker_task
            except asyncio.CancelledError:
                pass
            self._action_queue_worker_task = None

        await self._close_neuro_connection()

        self._bank_file_path = None
        self._bank_change_queue = None
        self._bank_natural_event_counter = 0
        self._backup_bank_id = None
        self._last_backup_bank_id = None
        self._last_active_changed_bank_contents = None
        self._last_parsed_bank_data = {}
        self._integration_startup = True
        self._in_mission = None
        self._game_is_paused = False
        self._game_is_blocking = False
        self._game_state_active_value = 0
        self._last_game_state_active_value = 0
        self._game_state_active_last_changed_time = 0.0
        self._game_state_active_timeout_handled_value = None
        self._last_parsed_context = {}
        self._active_force_groups = []
        self._active_actions = {}
        self._action_queue = deque()
        self._action_queue_condition = asyncio.Condition()
        self._action_queue_blocked_until = 0.0
        self._bank_write_lock = None
        self._awaiting_neuro_response = False
        self._pending_non_silent_context_ids.clear()
        self._non_silent_context_send_id = 0
        self._auto_act_last_reset_time = 0.0
        self._auto_act_wakeup_event.clear()
        self._session_id = None
        self._character_id = "neuro"
        self._display_name = "Neuro-sama"
