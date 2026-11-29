# SAHYOG Hackathon Demo APKs (PC Backend Ready)

These debug APKs are built from the verified SAHYOG Flutter + FastAPI + AI/ML integration build (`build/android-apk` @ `c25aea3`) with local HTTP enabled (`usesCleartextTraffic=true`) so your PC can run directly as the backend.

> Split-ABI debug APKs are provided so each file stays under GitHub's 100 MB file limit.

## Which APK to Download

| File | Size | SHA-256 | Device |
|---|---:|---|---|
| `sahyog-debug-arm64-v8a.apk` | 77,132,363 bytes (~73.6 MB) | `080F22703619A8C1D4E7BB21B44AE65FD0104D8AA70450E2D1DACABA24A7D537` | **Physical Android Phone** (most modern Android phones) |
| `sahyog-debug-x86_64.apk` | 62,254,916 bytes (~59.4 MB) | `A6FD3B81E55481304B2AE9BD053A65FB9D7C77D8FB34D57E800E01E9DA0ADB9A` | **Android Emulator** running on Windows / Mac / Linux |

## How to Connect to Your PC Backend

1. **On Android Emulator (`sahyog-debug-x86_64.apk`):**
   - Start backend via `.\start_sahyog.ps1` (`127.0.0.1:8000`).
   - App defaults to `http://10.0.2.2:8000/api/v1` and connects automatically.

2. **On Physical Android Phone (`sahyog-debug-arm64-v8a.apk`):**
   - Start uvicorn bound to your PC LAN interface: `python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000`
   - In the app, go to **About -> Backend Connectivity**, enter `http://<YOUR-PC-LAN-IP>:8000/api/v1`, and tap **Apply & Test Connection**.
   - Alternatively over USB: run `adb reverse tcp:8000 tcp:8000` and tap **ADB / Local (127.0.0.1)**.
