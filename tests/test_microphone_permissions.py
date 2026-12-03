import sys
import types
import unittest
from unittest.mock import Mock, patch

from audio.permissions import ensure_microphone_access
from audio.capture import AudioCapture


class TestMicrophonePermissions(unittest.TestCase):
    def check_status(self, status, granted=True):
        device = Mock()
        device.authorizationStatusForMediaType_.return_value = status
        device.requestAccessForMediaType_completionHandler_.side_effect = (
            lambda media, callback: callback(granted)
        )
        module = types.SimpleNamespace(AVCaptureDevice=device, AVMediaTypeAudio="audio")
        with patch("audio.permissions.sys.platform", "darwin"), patch.dict(sys.modules, AVFoundation=module):
            ensure_microphone_access()
        return device

    def test_undetermined_requests_permission(self):
        self.check_status(0).requestAccessForMediaType_completionHandler_.assert_called_once()

    def test_authorized_does_not_prompt(self):
        self.check_status(3).requestAccessForMediaType_completionHandler_.assert_not_called()

    def test_denied_and_restricted_explain_settings(self):
        for status in (1, 2):
            with self.subTest(status=status), self.assertRaisesRegex(PermissionError, "Системные настройки"):
                self.check_status(status)

    def test_declined_request(self):
        with self.assertRaises(PermissionError):
            self.check_status(0, granted=False)

    def test_authorization_precedes_portaudio(self):
        with patch("audio.capture.ensure_microphone_access", side_effect=PermissionError), patch("audio.capture.pyaudio.PyAudio") as pa:
            with self.assertRaises(PermissionError):
                AudioCapture().__enter__()
            pa.assert_not_called()

    def test_refresh_reinitializes_device_discovery(self):
        capture = AudioCapture()
        old_pa = Mock()
        capture._pyaudio = old_pa
        new_pa = Mock()
        new_pa.get_device_count.return_value = 1
        new_pa.get_device_info_by_index.return_value = {
            "name": "fifine Microphone", "maxInputChannels": 1, "defaultSampleRate": 48000,
        }
        with patch("audio.capture.pyaudio.PyAudio", return_value=new_pa):
            devices = capture.refresh_input_devices()
        old_pa.terminate.assert_called_once()
        self.assertEqual(devices[0].name, "fifine Microphone")

    def test_refresh_does_not_interrupt_recording(self):
        capture = AudioCapture()
        capture._is_capturing = True
        with self.assertRaises(RuntimeError):
            capture.refresh_input_devices()
