# SAHYOG Mobile APK (sahyog.apk)

Single universal Android APK compatible with **all physical Android phones** (rm64-v8a and rmeabi-v7a) as well as Android emulators (x86_64).

- **File:** `sahyog.apk`
- **Size:** 49944858 bytes (~47.6 MB)
- **SHA-256:** `3A5D8657FF82AE9DF8D4425D44F9AC0F61F44E885D8ABAF9DB2689EAEA2AC63F`
- **Package ID:** `com.sahyog.sahyog_mobile`

## Quick Setup (Phone + Laptop Backend)

1. Start the SAHYOG FastAPI backend on your laptop bound to all interfaces:
   `powershell
   python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
   `
2. Make sure Windows Defender Firewall permits inbound TCP port `8000` on your Wi-Fi network (if your phone cannot reach the laptop IP, run in Admin PowerShell: `New-NetFirewallRule -DisplayName "SAHYOG Backend 8000" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow`).
3. Download and install `sahyog.apk` on your Android phone.
   - Default compiled laptop Wi-Fi URL: `http://192.168.23.140:8000/api/v1`
   - To point to a different laptop IP, USB ADB forward, or HTTPS server anytime, open **About -> Backend Connectivity** inside the app and tap **Apply & Test Connection**.