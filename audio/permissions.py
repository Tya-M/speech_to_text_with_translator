"""Explicit macOS microphone authorization before initializing CoreAudio."""

import sys
import threading


def ensure_microphone_access() -> None:
    if sys.platform != "darwin":
        return

    try:
        from AVFoundation import AVCaptureDevice, AVMediaTypeAudio
    except ImportError as exc:
        raise RuntimeError(
            "Для запроса доступа к микрофону установите pyobjc-framework-AVFoundation."
        ) from exc

    status = AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)
    if status == 3:  # AVAuthorizationStatusAuthorized
        return
    if status == 0:  # AVAuthorizationStatusNotDetermined
        completed = threading.Event()
        result = []

        def on_permission(granted):
            result.append(bool(granted))
            completed.set()

        AVCaptureDevice.requestAccessForMediaType_completionHandler_(
            AVMediaTypeAudio, on_permission
        )
        if not completed.wait(timeout=60):
            raise RuntimeError(
                "Ожидание разрешения микрофона истекло. Ответьте на запрос macOS "
                "и перезапустите приложение."
            )
        if result[0]:
            return

    raise PermissionError(
        "Нет доступа к микрофону. Откройте Системные настройки → "
        "Конфиденциальность и безопасность → Микрофон и разрешите доступ "
        "Voice Translator (или Терминалу, если запускаете через него). "
        "Затем перезапустите приложение."
    )
