"""Regression tests for GUI callback and engine lifecycle boundaries."""

import threading
import unittest
import queue
from unittest.mock import Mock, patch

from app.gui import VoiceTranslatorApp, TranscriptEntry
from utils.threading_utils import EngineManager, RecognitionResult, ThreadSafeQueue


class _FakeRoot:
    def __init__(self):
        self.cancelled = []

    def after_cancel(self, timer_id):
        self.cancelled.append(timer_id)


class _FakeText:
    def __init__(self):
        self.deleted = []
        self.unset_marks = []

    def mark_names(self):
        return ["partial_start"]

    def delete(self, start, end):
        self.deleted.append((start, end))

    def mark_unset(self, name):
        self.unset_marks.append(name)

    def tag_remove(self, tag, start, end):
        pass


class TestGuiLifecycle(unittest.TestCase):
    def test_dictation_failure_reason_survives_ui_compaction(self):
        for reason in ("микрофон не подключён", "ошибка модели — модель не загружена",
                       "микрофон передаёт тишину", "слишком тихий сигнал"):
            with self.subTest(reason=reason):
                notice, _ = VoiceTranslatorApp._compact_dictation_status("Не распознано: " + reason)
                self.assertEqual(notice, "Диктовка: " + reason)

    def test_dictation_empty_results_are_not_reported_as_success_or_recording(self):
        for message in ("Ничего не распознано", "Пустая запись"):
            with self.subTest(message=message):
                notice, _ = VoiceTranslatorApp._compact_dictation_status(message)
                self.assertEqual(notice, "Диктовка: ничего не распознано")

    def test_dictation_recognized_result_has_success_status(self):
        notice, _ = VoiceTranslatorApp._compact_dictation_status("Распознано: Привет")
        self.assertEqual(notice, "Диктовка: распознано")

    def _app_for_worker_test(self):
        app = object.__new__(VoiceTranslatorApp)
        app._ui_queue = queue.SimpleQueue()
        app._audio_level_lock = threading.Lock()
        app._latest_audio_level = None
        app._is_closing = False
        app.root = Mock()
        app.root.after.side_effect = AssertionError("worker called Tk")
        app.level_meter = Mock()
        return app

    def test_run_enables_dictation_without_button_press(self):
        app = self._app_for_worker_test()
        app.root.after.side_effect = None
        for name in ("_create_window", "_create_ui", "_setup_bindings",
                     "_start_init_thread", "_start_polling", "_observe_system_wake",
                     "_start_dictation"):
            setattr(app, name, Mock())
        with patch("app.gui.DICTATION_AVAILABLE", True):
            app.run()
        app.root.after.assert_called_once_with(0, app._start_dictation)
        app.root.mainloop.assert_called_once()

    def test_wake_restarts_active_dictation(self):
        app = self._app_for_worker_test()
        app._dictation_active = True
        app._wake_restart_timer = None
        app.root.after.side_effect = None
        app._stop_dictation = Mock()
        app._start_dictation = Mock()
        app._recover_dictation_after_wake()
        delay, callback = app.root.after.call_args.args
        self.assertEqual(delay, 2000)
        callback()
        app._stop_dictation.assert_called_once()
        app._start_dictation.assert_called_once()

    def test_wake_respects_manual_disable_and_close(self):
        for closing, active in [(False, False), (True, True)]:
            app = self._app_for_worker_test()
            app._is_closing = closing
            app._dictation_active = active
            app._wake_restart_timer = None
            app._recover_dictation_after_wake()
            app.root.after.assert_not_called()
            app._stop_dictation = Mock()
            app._start_dictation = Mock()
            app._restart_dictation_after_wake()
            app._start_dictation.assert_not_called()

    def test_old_process_exit_does_not_disable_restarted_dictation(self):
        app = self._app_for_worker_test()
        app._dictation_active = True
        app._dictation_proc = Mock()
        current = app._dictation_proc
        app._on_dictation_exit(-15, Mock())
        self.assertTrue(app._dictation_active)
        self.assertIs(app._dictation_proc, current)

    def test_audio_worker_coalesces_levels_without_calling_tk(self):
        app = self._app_for_worker_test()
        worker = threading.Thread(target=lambda: [app._on_audio_level(i / 1000) for i in range(1000)])
        worker.start()
        worker.join(timeout=1)
        self.assertFalse(worker.is_alive())
        app.root.after.assert_not_called()
        app.level_meter.set_level.assert_not_called()
        app.root.after.side_effect = None
        app._poll_ui()
        app.level_meter.set_level.assert_called_once_with(0.999)

    def test_worker_callbacks_run_on_ui_thread(self):
        app = self._app_for_worker_test()
        called_on = []
        worker = threading.Thread(target=lambda: app._post_ui(lambda: called_on.append(threading.get_ident())))
        worker.start()
        worker.join(timeout=1)
        self.assertEqual(called_on, [])
        app.root.after.assert_not_called()
        app.root.after.side_effect = None
        app._poll_ui()
        self.assertEqual(called_on, [threading.get_ident()])

    def test_close_discards_pending_ui_callbacks(self):
        app = self._app_for_worker_test()
        callback = Mock()
        app._post_ui(callback)
        app._is_closing = True
        app._poll_ui()
        app._post_ui(callback)
        callback.assert_not_called()
        app.root.after.assert_not_called()

    def test_microphone_polling_skips_capture_and_dictation(self):
        for recording, dictation in ((True, False), (False, True)):
            with self.subTest(recording=recording, dictation=dictation):
                app = self._app_for_worker_test()
                app.root.after.side_effect = None
                app.audio_capture = Mock()
                app.engine_manager = EngineManager()
                app._is_recording = recording
                app._dictation_active = dictation
                app._microphone_refresh_thread = None
                app._poll_microphones()
                app.audio_capture.refresh_input_devices.assert_not_called()
                app.root.after.assert_called_once_with(5000, app._poll_microphones)

    def test_microphone_changes_are_discovered_in_worker_applied_on_ui(self):
        app = self._app_for_worker_test()
        app.root.after.side_effect = None
        app.audio_capture = Mock()
        app.audio_capture.refresh_input_devices.return_value = ["Fifine"]
        app.engine_manager = EngineManager()
        app._is_recording = False
        app._dictation_active = False
        app._microphone_refresh_thread = None
        app.audio_devices = []
        app._update_device_list = Mock()
        app._poll_microphones()
        app._microphone_refresh_thread.join(timeout=1)
        app._update_device_list.assert_not_called()
        app._poll_ui()
        self.assertEqual(app.audio_devices, ["Fifine"])
        app._update_device_list.assert_called_once()

    def _app_for_transcript_test(self):
        app = object.__new__(VoiceTranslatorApp)
        app._transcript_lock = threading.Lock()
        app._transcript_generation = 0
        app.result_queue = ThreadSafeQueue()
        app._partial_timer_id = "timer-1"
        app._pending_partial_text = "старый partial"
        app._last_applied_partial = "старый partial"
        app.transcript = [TranscriptEntry("старый текст")]
        app.root = _FakeRoot()
        app.text_area = _FakeText()
        app._partial_mark_name = "partial_start"
        return app

    def test_clear_invalidates_pending_results_and_partial_callbacks(self):
        app = self._app_for_transcript_test()
        stale = RecognitionResult("старый результат", is_final=True)
        app._enqueue_recognition_result(stale)

        app._clear_transcript()

        self.assertEqual(app._transcript_generation, 1)
        self.assertFalse(app._is_current_result(stale))
        self.assertIsNone(app.result_queue.get_nowait())
        self.assertEqual(app._pending_partial_text, "")
        self.assertIsNone(app._partial_timer_id)
        self.assertEqual(app.transcript, [])
        self.assertEqual(app.root.cancelled, ["timer-1"])

    def test_engine_manager_rejects_nested_switch(self):
        manager = EngineManager()

        with manager.switch_engine():
            self.assertTrue(manager.is_switching)
            with self.assertRaises(RuntimeError):
                with manager.switch_engine():
                    pass

        self.assertFalse(manager.is_switching)

    def test_srt_segments_are_relative_and_non_overlapping(self):
        app = object.__new__(VoiceTranslatorApp)
        app.transcript = [
            TranscriptEntry("first", timestamp=100.0),
            TranscriptEntry("second", timestamp=100.2),
            TranscriptEntry("third", timestamp=101.0),
        ]

        segments = app._srt_segments()

        self.assertEqual((segments[0][1], segments[0][2]), (0.0, 0.5))
        for previous, current in zip(segments, segments[1:]):
            self.assertLessEqual(previous[2], current[1])
        self.assertEqual(app._format_srt_time(61.234), "00:01:01,234")


if __name__ == "__main__":
    unittest.main()
