# OCR to Excel: Android Mobile App Context & Architecture Guide
> **Updated: December 2, 2026** — Reflects the **52-column [`Customer_Master_GTInfiniti-Consignment_Entry.xlsx`](Customer_Master_GTInfiniti-Consignment_Entry.xlsx)** Excel schema (`ExcelService.lrFormat52Headers` / `lrFormat49Headers`), 3-step `StepIndicatorBar`, **4-tab `EditBiltyScreen` + `CustomizationDriverScreen`**, inline live searchable dropdowns ([`InlineSearchableDropdownField`](../lib/views/widgets/inline_searchable_dropdown_field.dart)), Save & Verify input preservation & selective red highlights across validation failures/Back/`PopScope`, optional `Consignee GSTIN`, mandatory `Description of Goods *` (`goods`), strictly calendar-validated `E-Way Bill Valid Upto` (`BatchItem.sanitizeEwbValidUpto`) isolated from Driver `Valid Up to *`, and local Wi-Fi configuration + LAN auto-discovery via [`AppConfigService`](../lib/services/app_config_service.dart) (default `http://192.168.1.4:8000`).

---

## 1. Executive Summary & Mobile Architecture

The **Android Mobile App** of the **OCR to Excel** system is a Flutter application tailored for **Box N Freight (BNF)** logistics field workers, branch managers, and warehouse supervisors.

### Key Architectural Strengths
* **Feature Parity with Web Portal**: Exports and previews the standardized **52-column BNF format** (`Customer_Master_GTInfiniti-Consignment_Entry.xlsx`), mirrors multi-page dossier upload, LR validation, version history, soft delete Recycle Bin, and export history.
* **Dual-Engine Extraction Architecture (Cloud + Offline)**:
  * **Primary (Cloud)**: FastAPI backend (`backend/main.py`) powered by Gemini Vision via [`GeminiBackendService`](../lib/services/gemini_backend_service.dart).
  * **Secondary (On-Device)**: Google ML Kit Text Recognition (`google_mlkit_text_recognition`) paired with `DynamicStructureDetector` & `FormatParserService` when the server is unreachable.
* **Centralized Server URL & Local Wi-Fi Discovery ([`AppConfigService`](../lib/services/app_config_service.dart))**:
  * Default server URL: `http://192.168.1.4:8000` (local Wi-Fi LAN default).
  * `ENV_MODE` defaults to `'auto'`, supporting automatic same-Wi-Fi discovery (UDP port `8001` / HTTP subnet probe on port `8000`) as well as manual Server URL configuration stored in `SharedPreferences`.
* **Local Storage & Public Downloads Access**: Saves `.xlsx` workbooks to app storage and public device `Downloads` via [`ExcelService`](../lib/services/excel_service.dart).
* **State Management**: Reactive state management via [`BatchProcessingController`](../lib/state/batch_controller.dart) (`ChangeNotifier`).

---

## 2. Technical Stack & Dependencies

### Environment & SDKs
* **App Package / Version**: `ocr_to_excel` v`1.0.1+2` ([`pubspec.yaml`](../pubspec.yaml))
* **Application ID**: `com.example.ocr_to_excel` ([`android/app/build.gradle.kts`](../android/app/build.gradle.kts))
* **Flutter SDK**: 3.47.5 (`stable`)
* **Dart SDK**: 3.13.4
* **Android Compile SDK / Min SDK**: `compileSdk = 37`, `minSdk = 29` (Android 10+)
* **JDK Compatibility**: Java / Kotlin `JVM_17`
* **Gradle Wrapper**: 9.3.1

### Dependencies ([`pubspec.yaml`](../pubspec.yaml))
```yaml
dependencies:
  flutter:
    sdk: flutter
  cupertino_icons: ^1.0.8
  google_mlkit_text_recognition: ^0.17.1  # Local on-device ML OCR engine
  image_picker: ^1.2.3                   # Camera and gallery intake
  camera: ^0.12.2                        # Multi-page camera capture flow
  file_picker: ^13.1.0                   # PDF / document selection
  permission_handler: ^13.0.2            # Runtime permissions (Camera, Storage)
  excel: ^4.0.6                          # Client-side 52-col .xlsx generator
  path_provider: ^2.1.6                  # App sandbox directories
  share_plus: ^13.3.0                    # Android system share sheet integration
  open_filex: ^4.7.0                     # System Excel viewer integration
  uuid: ^4.6.0                           # Unique IDs for batch items
  image: ^4.3.0                          # Image decoding & rotation
  http: ^1.2.2                           # REST client for FastAPI backend
  http_parser: ^4.0.2                    # Multipart upload media types
  shared_preferences: ^2.3.2             # Persistent user credentials & server URL
  crypto: ^3.0.3                         # Hashing for duplicate & lifecycle tracking
```

---

## 3. Mobile Workflow & Key Screens

Coordinated by [`StepIndicatorBar`](../lib/views/widgets/step_indicator_bar.dart) (3 global steps: `Upload LR` -> `LR & Master Verification` -> `LR List`) across [`lib/views/`](../lib/views/):

```text
[LoginScreen] -> [HomeScreen] -> [OcrProcessingDialog / Camera / Gallery / PDF]
                                       |
                                       v
                            [EditBiltyScreen (4 Tabs)]
                                       |
                                       v
                        [CustomizationDriverScreen (Master & Driver)]
                                       |
                                       v
    [BatchQueueScreen (LR List)] <-> [ExcelPreviewScreen] -> [ExcelGeneratedScreen]
                                 \-> [FileHistoryScreen]
```

### 1. Login & Server Configuration ([`login_screen.dart`](../lib/views/login_screen.dart))
* Mobile (`+91`) and Full Name intake with OTP verification (`POST /api/auth/login`, `/send-otp`, `/verify-otp`).
* Persists session credentials (`bnf_user_mobile`, `bnf_user_name`, `bnf_user_token`) in `SharedPreferences`.

### 2. Intake & Upload Hub ([`home_screen.dart`](../lib/views/home_screen.dart))
* Supports Camera ([`camera_scan_screen.dart`](../lib/views/screens/camera_scan_screen.dart)), Gallery, multi-page capture ([`multi_page_scan_screen.dart`](../lib/views/screens/multi_page_scan_screen.dart)), and PDFs (enforces 15-page max limit).
* Displays *Previously Uploaded LRs* synced with cloud storage, with one-tap removal from history and duplicate LR protection.
* Server URL dialog allows switching/testing the local Wi-Fi URL (default `http://192.168.1.4:8000`) or manual LAN override.

### 3. Verify & Edit LR (4-Tab Editor) ([`edit_bilty_screen.dart`](../lib/views/screens/edit_bilty_screen.dart))
* **Tab 0 — Basic Details**: `grno (*)` (LR / Consignment No. *), `grdt *` (LR Date *), `ewaybilldt` (E-Way Bill Date), `Customer Name *` ([`InlineSearchableDropdownField`](../lib/views/widgets/inline_searchable_dropdown_field.dart)), `orgrefcode`, `destrefcode`, `PickupPoint`, `DeliveryPoint`, `Vehicle No *`, `Vehicle Type *` (inline searchable dropdown).
* **Tab 1 — Consignor / Consignee**: `cngr *`, `cngrgstno *`, `cnge *`, `cngegstno *` (**Consignee GSTIN** — **optional**, still 15-char GSTIN format-validated if non-empty).
* **Tab 2 — Cargo Details**: `goods` (**Description of Goods *** — **mandatory**, inline searchable dropdown against `GoodsMaster.xlsx` with `_goods_manual` flag preserving manual entries), `bookedpckgs`, `packing`, `bookedaweight`, `bookedcweight`, `pmark`, `valgoods`.
* **Tab 3 — Other Details**: `productcode`, `ewaybillno`, `Valid Upto` (**E-Way Bill Valid Upto** — strictly validated via `BatchItem.sanitizeEwbValidUpto()`, cleared to `''` if invalid/placeholder, never falls back to Driver DL `Valid Up to *`), `invoiceno`, `invoiedt`, `grtype`, `oamount`.
* **Selective Highlight**: Uses `BatchItem.mandatoryKeys` so only empty mandatory fields turn red (`0xFFDC2626` / `0xFFFEF2F2`); optional empty fields like `Consignee GSTIN` never turn red.

### 4. LR Customization & Driver Details ([`customization_driver_screen.dart`](../lib/views/screens/customization_driver_screen.dart))
* **Inline Live Searchable Dropdowns**: `Customer Name *`, `Department` (optional, validated against `ManiFest.xlsx`), `Counter *` (mandatory, validated against `BookingCounterMast.xlsx`), and `Product Type *` (`Surface-FTL`, `Surface-PTL`, `Global-TT`, `Global-MT`, `AIR`). Typing filters matches live without tapping a separate search button.
* **Driver Information & Freight**: `Freight *`, `Driver Name *`, `Mobile No. *`, `Liscense No *`, `Valid Up to *` (`_licenseValidController`, strictly isolated from E-Way Bill `Valid Upto`). `driver_master.json` auto-fill is disabled; fields stay blank unless present in the uploaded LR/DL or entered manually.
* **Save & Verify Value Preservation**:
  * `_saveAndVerify()` calls `_collectUpdatedItem()` and `widget.controller.updateItem(candidate)` **before** any master, duplicate, or mandatory check so partial user inputs are never cleared or reset on failure.
  * Returning to `EditBiltyScreen` via **Fix Incomplete Field**, **Back to LR Data**, AppBar Back, or Android system Back (`PopScope`) invokes `_saveCurrentStateAndReturn()`, keeping all entered Screen 4b and Step 2 values intact.

### 5. Mandatory Fields (`BatchItem.mandatoryKeys` in [`batch_item.dart`](../lib/models/batch_item.dart))
* **15 Model Mandatory Keys (`BatchItem.mandatoryKeys` / `isVerified`)**:
  `grno (*)`, `grdt *`, `Customer Name *`, `Vehicle No *`, `Vehicle Type *`, `cngr *`, `cnge *`, `cngrgstno *`, `goods` (`Description of Goods *`), `Driver Name *`, `Mobile no   *`, `Liscense No *`, `Valid Up to *`, `Loading Start date *`, and `freight  *`.
* **Additional Screen 4b Master Dropdown Checks (`_saveAndVerify()`)**: Also enforces non-empty `Counter`, `Vehicle Category`, and `Product Type`.
* **Optional (Format-Checked When Non-Empty)**: `cngegstno *` (`Consignee GSTIN`), `Valid Upto` (`E-Way Bill Valid Upto`), `Depatment Name` (`Department` validated if entered).

### 6. Batch Queue, Preview, Export & Lifecycle History
* [`batch_queue_screen.dart`](../lib/views/screens/batch_queue_screen.dart): Shows verified LRs, direct `Download Excel` trigger (syncing backend audit snapshots + local `.xlsx` download), and export state badges.
* [`excel_preview_screen.dart`](../lib/views/screens/excel_preview_screen.dart): Sheet 1 (**BNF Import Format — 52 Columns** via `ExcelService.lrFormat52Headers`) and Export History / Audit log, preserving manual `goods` (`_goods_manual`) and separating `ValidUpto` from `DrivingValidUpto`.
* [`excel_generated_screen.dart`](../lib/views/screens/excel_generated_screen.dart): Displays export metadata, Downloads saving, system Excel viewer (`open_filex`), and share actions (`share_plus`).
* [`file_history_screen.dart`](../lib/views/screens/file_history_screen.dart): Field diffs, version restore, soft-deleted Recycle Bin restore, and 30-day retention controls.

---

## 4. Field Rules & E-Way Bill Date Separation (Android & [`ExcelService`](../lib/services/excel_service.dart))

1. **52-Column GTInfiniti Schema Preserved**:
   - `ExcelService.lrFormat52Headers` (aliased as `ExcelService.lrFormat49Headers`) and `DocumentSchema.grBnf` (`lib/config/document_schema.dart`) preserve the exact 52 exported columns (zero asterisks).
2. **E-Way Bill `Valid Upto` vs Driver DL `Valid Up to *`**:
   - `BatchItem.sanitizeEwbValidUpto()` (and `ExcelService.sanitizeEwbValidUpto()`) performs strict calendar validation (`DD-MM-YYYY`, year `2000..2100`, rejecting placeholders like `N/A`, `-`, `null` and calendar rollovers like `31/02/2026`).
   - Other date fields (`grdt *`, `Valid Up to *`, `invoiedt`, `ewaybilldt`, `Loading Start date *`) use `ExcelService.formatToDdMmYyyy()` and are unaffected by EWB strict sanitization.
   - `BatchItem.resolveField()`, `EditBiltyScreen`, `BatchProcessingController._enrichExtractedRecord()`, `ExcelPreviewScreen`, `ExcelGeneratedScreen`, and `ExcelService.generateExcelBytes()` keep `ValidUpto` / `Valid Upto` strictly separate from `DrivingValidUpto` / `Valid Up to *` / `valid_upto`. `TransitDays` is computed strictly between `GrDate` and sanitized `ValidUpto`.

---

## 5. Android Manifest, HTTP & Permissions

In [`android/app/src/main/AndroidManifest.xml`](../android/app/src/main/AndroidManifest.xml) and [`android/app/src/main/res/xml/network_security_config.xml`](../android/app/src/main/res/xml/network_security_config.xml):
* **Permissions**: `CAMERA`, `INTERNET`, `READ_MEDIA_IMAGES` (Android 13+), `READ_EXTERNAL_STORAGE` (`maxSdkVersion="32"`).
* **Cleartext HTTP Enabled**: `android:usesCleartextTraffic="true"` and `<base-config cleartextTrafficPermitted="true">` allow direct communication with local Wi-Fi FastAPI servers (e.g. `http://192.168.1.4:8000`).

---

## 6. Building, Testing & Installing the Android APK

### Building the Release APK
From the project root (`C:\Users\DELL\OCR_project\ocr_to_excel\ocr_to_excel`):
```powershell
flutter build apk --release
```
Sync to `/download-apk` release paths when distributing locally:
```powershell
Copy-Item -Force "build\app\outputs\flutter-apk\app-release.apk" "releases\ocr_to_excel.apk"
Copy-Item -Force "build\app\outputs\flutter-apk\app-release.apk" "releases\app-release.apk"
```

### Current Release Artifact
* **Build Output**: [`build/app/outputs/flutter-apk/app-release.apk`](../build/app/outputs/flutter-apk/app-release.apk)
* **Backend Served APK (`/download-apk`)**: [`releases/ocr_to_excel.apk`](../releases/ocr_to_excel.apk)
* **Size**: ~109.2 MB (`114,492,454` bytes)
* **Signing**: Debug signing key configured for testing/sideloading.

### Installing via ADB
```powershell
adb install -r "build\app\outputs\flutter-apk\app-release.apk"
```

### Android Regression Tests
```powershell
flutter test test/save_verify_and_field_fixes_test.dart test/three_fixes_requested_test.dart test/four_requirements_flutter_test.dart test/web_parity_features_test.dart test/web_business_logic_parity_test.dart test/date_range_filter_parity_test.dart test/excel_service_test.dart test/customization_driver_screen_test.dart test/batch_2_cancel_button_test.dart
```
* [`test/save_verify_and_field_fixes_test.dart`](../test/save_verify_and_field_fixes_test.dart): Verifies partial Save & Verify value preservation across modal, tabs, and AppBar Back, selective red error highlighting, optional `Consignee GSTIN`, mandatory `Description of Goods *`, strict `Valid Upto` sanitization & DL separation across UI and 52-column `.xlsx` generation.
