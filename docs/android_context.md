# OCR to Excel: Android Mobile App Context & Architecture Guide
> **Updated: December 4, 2026** — Reflects the **58-column [`Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx`](Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx)** Excel schema (`ExcelService.lrFormat58Headers` / `lrFormat52Headers` / `lrFormat49Headers`), **24-hour (`HH:MM`) Combined Text Input + Compact Anchored Clock Picker** (`_CompactLoadingTimePickerDialog` in [`date_picker_field_helper.dart`](../lib/views/widgets/date_picker_field_helper.dart): `00–23` Hour, `00–59` Minute, `Selected Time` preview, `Cancel`/`Save`, keyboard-aware bounds, zero `AM/PM`, native `TimeCellValue` with `hh:mm` format), 3-step `StepIndicatorBar`, **4-tab `EditBiltyScreen` + `CustomizationDriverScreen`**, **17 mandatory `BatchItem.mandatoryKeys`** (`ShipmentNo` on Tab 1, `Loading Start date *` & `LoadingTime` on Tab 2; optional `Consignee GSTIN`, `OrderNo`, `OrderDate`; auto-computed `ExpectedDeliveryDate` & `Transit Days` on Tab 3), inline live searchable dropdowns ([`InlineSearchableDropdownField`](../lib/views/widgets/inline_searchable_dropdown_field.dart)), Save & Verify input preservation & selective red highlights across validation failures/Back/`PopScope`, and centralized default test server configuration via [`AppConfigService`](../lib/services/app_config_service.dart) pointing to **`http://122.179.131.232:9015`** (Auto LAN discovery off by default; manual save & explicit `Auto-Detect Wi-Fi` preserved) plus fresh release APK builds (`109.4MB`).

---

## 1. Executive Summary & Mobile Architecture

The **Android Mobile App** of the **OCR to Excel** system is a Flutter application tailored for **Box N Freight (BNF)** logistics field workers, branch managers, and warehouse supervisors.

### Key Architectural Strengths
* **Feature Parity with Web Portal**: Exports and previews the standardized **58-column BNF format** (`Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx`), mirrors multi-page dossier upload, LR validation, version history, soft delete Recycle Bin, and export history.
* **Dual-Engine Extraction Architecture (Cloud + Offline)**:
  * **Primary (Cloud)**: FastAPI backend (`backend/main.py`) powered by Gemini Vision via [`GeminiBackendService`](../lib/services/gemini_backend_service.dart).
  * **Secondary (On-Device)**: Google ML Kit Text Recognition (`google_mlkit_text_recognition`) paired with `DynamicStructureDetector` & `FormatParserService` when the server is unreachable.
* **Centralized Server URL Configuration ([`AppConfigService`](../lib/services/app_config_service.dart))**:
  * **Default Server URL**: `'http://122.179.131.232:9015'` (`_wsUrl = 'ws://122.179.131.232:9015/ws'`, no trailing slash so `/api/...` and `/extract-handwriting` join cleanly).
  * **Auto LAN Mode Off by Default (`_autoModeEnabled = false`, `_isLocalLanActive = false`)**: Fresh launches connect directly to the configured test server without stalling startup for Wi-Fi scans or switching to a local LAN server unless the user explicitly activates `Auto-Detect Wi-Fi` (`enableAutoModeAndDiscover()`) or saves a manual URL (`updateBaseUrl(..., manual: true)`) in `SharedPreferences`.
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
  excel: ^4.0.6                          # Client-side 58-col .xlsx generator (native dates + TimeCellValue)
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
* Server URL dialog (`_showServerConfigDialog`) defaults to `http://122.179.131.232:9015` and supports manual `Save URL` / `Test Connection` or explicit `Auto-Detect Wi-Fi` scanning.

### 3. Verify & Edit LR (4-Tab Editor) ([`edit_bilty_screen.dart`](../lib/views/screens/edit_bilty_screen.dart))
* **Tab 0 — Basic Details**: `grno (*)` (LR / Consignment No. *), `grdt *` (LR Date *), `Customer Name *` ([`InlineSearchableDropdownField`](../lib/views/widgets/inline_searchable_dropdown_field.dart)), `orgrefcode`, `destrefcode`, `PickupPoint`, `DeliveryPoint`, `Vehicle No *`, `Vehicle Type *` (inline searchable dropdown), `ewaybilldt` (E-Way Bill Date, defaults to LR Date).
* **Tab 1 — Consignor / Consignee**: `cngr *`, `cngrgstno *`, `cnge *`, `cngegstno *` (**Consignee GSTIN** — **optional**, still 15-char GSTIN format-validated if non-empty), `Reference` (optional), **`ShipmentNo`** (**Shipment No *** — **mandatory**).
* **Tab 2 — Cargo Details**: `goods` (**Description of Goods *** — **mandatory**, inline searchable dropdown against `GoodsMaster.xlsx` with `_goods_manual` flag preserving manual entries), `bookedpckgs`, `packing`, `bookedaweight`, `bookedcweight`, `pmark` (leave blank), `valgoods`, same-row `Row(key: Key('row_loading_date_time'))` containing **`Loading Start date *`** (`DD-MM-YYYY`) & **`LoadingTime`** (**Loading Time *** — combined `HH:MM` text input + right-side clock icon button opening the compact 24-hour picker), and same-row `Row(key: Key('row_order_no_date'))` containing optional **`OrderNo`** & **`OrderDate`** (`DD-MM-YYYY`).
* **Tab 3 — Other Details**: `productcode`, `ewaybillno`, `Valid Upto` (**E-Way Bill Valid Upto** — strictly validated via `BatchItem.sanitizeEwbValidUpto()`, cleared to `''` if invalid/placeholder, never falls back to Driver DL `Valid Up to *`), `invoiceno`, `invoiedt`, `grtype`, `oamount`, **`ExpectedDeliveryDate`** (`DD-MM-YYYY`), and **`Transit Days`** (auto-calculated with manual override tracking via `_loadingDateManual`, `_transitDaysManual`, `_expectedDeliveryManual`).
* **Selective Highlight & Non-Clearing Validation**: Uses `BatchItem.mandatoryKeys` and `_isFieldInvalidOrEmpty` so only empty/invalid mandatory fields (including invalid 24-hour `LoadingTime` with `'Required (HH:MM)'` / `'Enter valid HH:MM (00-23:00-59)'`) turn red without clearing previously entered text.

### 4. Compact 24-Hour Loading Time Picker ([`date_picker_field_helper.dart`](../lib/views/widgets/date_picker_field_helper.dart))
* Triggered via the clock icon button (`Key('time_picker_btn_LoadingTime')`) alongside the `HH:MM` manual text input (`Key('field_LoadingTime')`).
* Opens `_CompactLoadingTimePickerDialog` (`pickTimeForController`) as an anchored compact overlay dialog (`estPopupH = 216.0`, bounded `boxMaxH` above keyboard `MediaQuery.viewInsetsOf(context).bottom`), never covering the full screen or using full-screen bottom sheets.
* **Popup Controls**:
  * **Hour (`00–23`)** dropdown (`Key('loading_time_hour_dropdown')`)
  * **Minute (`00–59`)** dropdown (`Key('loading_time_minute_dropdown')`)
  * **Selected Time** preview (`Key('loading_time_preview')` displaying `--:--` or `HH:MM`)
  * **Cancel** button (`Key('loading_time_cancel_btn')`) — closes without changing prior text
  * **Save** button (`Key('loading_time_save_btn')`) — disabled until both Hour and Minute are selected; confirms `HH:MM`, updates text controller/state, and closes.
* Reopening initializes dropdowns with the currently valid `HH:MM` value; `AM`/`PM` is neither displayed nor accepted.

### 5. LR Customization & Driver Details ([`customization_driver_screen.dart`](../lib/views/screens/customization_driver_screen.dart))
* **Inline Live Searchable Dropdowns**: `Customer Name *`, `Department` (optional, validated against `ManiFest.xlsx`), `Counter *` (mandatory, validated against `BookingCounterMast.xlsx`), and `Product Type *` (`Surface-FTL`, `Surface-PTL`, `Global-TT`, `Global-MT`, `AIR`). Typing filters matches live without tapping a separate search button.
* **Driver Information & Freight**: `Freight *`, `Driver Name *`, `Mobile No. *`, `Liscense No *`, `Valid Up to *` (`_licenseValidController`, strictly isolated from E-Way Bill `Valid Upto`). `driver_master.json` auto-fill is disabled; fields stay blank unless present in the uploaded LR/DL or entered manually.
* **Save & Verify Value Preservation**:
  * `_saveAndVerify()` calls `_collectUpdatedItem()` and `widget.controller.updateItem(candidate)` **before** any master, duplicate, or mandatory check so partial user inputs are never cleared or reset on failure.
  * Returning to `EditBiltyScreen` via **Fix Incomplete Field**, **Back to LR Data**, AppBar Back, or Android system Back (`PopScope`) invokes `_saveCurrentStateAndReturn()`, keeping all entered Screen 4b and Step 2 values intact.

### 6. Mandatory Fields (`BatchItem.mandatoryKeys` in [`batch_item.dart`](../lib/models/batch_item.dart))
* **17 Model Mandatory Keys (`BatchItem.mandatoryKeys` / `isVerified`)**:
  `grno (*)`, `grdt *`, `Customer Name *`, `Vehicle No *`, `Vehicle Type *`, `ShipmentNo`, `cngr *`, `cnge *`, `cngrgstno *`, `goods` (`Description of Goods *`), `Driver Name *`, `Mobile no   *`, `Liscense No *`, `Valid Up to *`, `Loading Start date *`, `LoadingTime`, and `freight  *`.
* **Additional Screen 4b Master Dropdown Checks (`_saveAndVerify()`)**: Also enforces non-empty `Counter`, `Vehicle Category`, and `Product Type`.
* **Optional (Format-Checked When Non-Empty)**: `cngegstno *` (`Consignee GSTIN`), `Valid Upto` (`E-Way Bill Valid Upto`), `Depatment Name` (`Department` validated if entered), `OrderNo`, `OrderDate`, `Reference`, `ExpectedDeliveryDate`.

### 7. Batch Queue, Preview, Export & Lifecycle History
* [`batch_queue_screen.dart`](../lib/views/screens/batch_queue_screen.dart): Shows verified LRs, direct `Download Excel` trigger (syncing backend audit snapshots + local `.xlsx` download), and export state badges.
* [`excel_preview_screen.dart`](../lib/views/screens/excel_preview_screen.dart): Sheet 1 (**BNF Import Format — 58 Columns** via `ExcelService.lrFormat58Headers` / `lrFormat52Headers`, displaying 24-hour `HH:MM` `LoadingTime` in Column `BF`) and Export History / Audit log.
* [`excel_generated_screen.dart`](../lib/views/screens/excel_generated_screen.dart): Displays export metadata, Downloads saving, system Excel viewer (`open_filex`), and share actions (`share_plus`).
* [`file_history_screen.dart`](../lib/views/screens/file_history_screen.dart): Field diffs, version restore, soft-deleted Recycle Bin restore, and 30-day retention controls.

* **E-Way Bill API Integration (`lib/`)**:
  - `ExtractionResult` and `BatchItem` store `ewaybillEnrichment` (preserving both `updated_fields`, per-row `api_field_values`, and shared `ocr_field_values` across `normalizeEwbEnrichment`) and `ewaybillManualFields` across local JSON (`toLocalJson`/`fromLocalJson`), recent history, and cloud DB (`toCloudDoc`/`fromCloudDoc`) while keeping older records without metadata backward compatible (`BatchItem.normalizeEwbEnrichment`).
  - `GeminiBackendService` parses `ewaybill_enrichment` from `/extract-handwriting` responses and provides `lookupEwaybillDetails()` calling `POST /api/ewaybill/lookup` (`client_source: 'android'`, forwarding `manualFields` and `ocrFieldValues`) with no Easy Way Bill credentials stored in the APK.
  - `BatchProcessingController._enrichExtractedRecord()` skips overwriting fields already present in `ewaybill_enrichment.updated_fields` and tags ML Kit offline fallback items (`ml_fallback`) with `status: 'offline'`.
  - `EditBiltyScreen` dynamically highlights any field present in `updated_fields` (including `orgrefcode`, `destrefcode`, `PickupPoint`, `DeliveryPoint`, and `Vehicle No *`) with a green outline (`#10B981`, yielding to mandatory red `#EF4444` validation), clears the green border and records `_ewbManualFields` on material manual edits (and mirrored `PickupPoint`/`DeliveryPoint` updates, including edits on shared non-green fields) while persisting `ewaybill_manual_fields` + `ocr_field_values` across local & cloud save/reopen, invalidates stale highlights to `refresh_required` when `ewaybillno` changes, renders responsive `E-Way Bill Status` beside/below `ewaybilldt` (`LayoutBuilder`), and omits UI Refresh buttons while making zero API calls inside `build()`.
  - `_syncSharedFieldAliases` matches backend `_sync_alias_if_present` and Web `syncSharedFieldAliasesWeb` by always updating canonical keys (`orgrefcode`/`Origen`, `destrefcode`/`Destination`, `PickupPoint`, `DeliveryPoint`, `Vehicle No *`/`vehno`) and updating optional legacy aliases only when already present without injecting extra keys, while `_reconcileSharedEwbFieldsAfterRowFetch` (invoked from `_fetchSingleEwbRow`) checks per-row `api_field_values` across successful rows to retain matching values, restore original `ocr_field_values` and remove green borders on conflicting shared fields, ignore failed retries alone, never overwrite `_ewbManualFields`, and preserve existing business logic for `Customer Name *`, `collectionstncode`, `Depatment Name`, `Counter`, and `Branch`.

---

## 4. Field Rules, Time Validation & 58-Col Excel Export ([`ExcelService`](../lib/services/excel_service.dart))

1. **58-Column GTInfiniti Schema Preserved**:
   - `ExcelService.lrFormat52Headers` (aliased as `ExcelService.lrFormat58Headers` and `ExcelService.lrFormat49Headers`) and `DocumentSchema.grBnf` ([`lib/config/document_schema.dart`](../lib/config/document_schema.dart)) export the exact 58 columns (`Branch` through `LoadingTime` at index `57` / Column `BF`, zero asterisks), enforce canonical-key precedence (`orgrefcode`, `Origen`, `destrefcode`, `Destination`, `PickupPoint`, `DeliveryPoint`, `Vehicle No *`) over stale legacy aliases in saved records, strip trailing state-code suffixes (`-(XX)`) on the four Excel location columns only, and convert `"FTL"` to `"F"` only at final Excel output.
2. **Strict 24-Hour `LoadingTime` & Native Excel Time Cells**:
   - `BatchItem.parseTimeHm()`, `BatchItem.parseStrictTime24h()`, `BatchItem.formatTime24h()`, and `BatchItem.formatTimeHhMm()` enforce `00–23` hours and `00–59` minutes while rejecting `AM`/`PM` letters.
   - `ExcelService._writeStyledCell()` writes valid `LoadingTime` values as native `TimeCellValue(hour, minute, second: 0)` with `CustomTimeNumFormat(formatCode: 'hh:mm')`.
3. **E-Way Bill `Valid Upto` vs Driver DL `Valid Up to *`**:
   - `BatchItem.sanitizeEwbValidUpto()` (and `ExcelService.sanitizeEwbValidUpto()`) performs strict calendar validation (`DD-MM-YYYY`, year `2000..2100`, rejecting placeholders like `N/A`, `-`, `null` and calendar rollovers like `31/02/2026`).
   - Other date fields (`grdt *`, `Valid Up to *`, `invoiedt`, `ewaybilldt`, `Loading Start date *`, `ExpectedDeliveryDate`, `OrderDate`) write native `DateTimeCellValue` cells formatted as `dd-mm-yyyy`.
   - `BatchItem.resolveField()`, `EditBiltyScreen`, `BatchProcessingController._enrichExtractedRecord()`, `ExcelPreviewScreen`, `ExcelGeneratedScreen`, and `ExcelService.generateExcelBytes()` keep `ValidUpto` strictly separate from `DrivingValidUpto` (`Valid Up to *` / `valid_upto`).

---

## 5. Android Manifest, HTTP & Permissions

In [`android/app/src/main/AndroidManifest.xml`](../android/app/src/main/AndroidManifest.xml) and [`android/app/src/main/res/xml/network_security_config.xml`](../android/app/src/main/res/xml/network_security_config.xml):
* **Permissions**: `CAMERA`, `INTERNET`, `READ_MEDIA_IMAGES` (Android 13+), `READ_EXTERNAL_STORAGE` (`maxSdkVersion="32"`).
* **Cleartext HTTP Enabled**: `android:usesCleartextTraffic="true"` and `<base-config cleartextTrafficPermitted="true">` permit direct HTTP traffic to the test backend (`http://122.179.131.232:9015`) as well as local Wi-Fi servers when selected.

---

## 6. Building, Testing & Installing the Android APK

### Building the Release APK
From the project root (`C:\Users\DELL\OCR_project\ocr_to_excel\ocr_to_excel`):
```powershell
flutter build apk --release
Copy-Item -Force "build\app\outputs\flutter-apk\app-release.apk" "app-release.apk"
```
Sync to `/download-apk` release paths when distributing from the FastAPI backend:
```powershell
Copy-Item -Force "build\app\outputs\flutter-apk\app-release.apk" "releases\ocr_to_excel.apk"
Copy-Item -Force "build\app\outputs\flutter-apk\app-release.apk" "releases\app-release.apk"
```

### Current Release Artifact (Built December 4, 2026)
* **Build Output**: [`build/app/outputs/flutter-apk/app-release.apk`](../build/app/outputs/flutter-apk/app-release.apk)
* **Root Convenience Copy**: [`app-release.apk`](../app-release.apk)
* **Size & Hash**: `114,738,242` bytes (`109.4MB`), SHA-256 `39b25317cecde52a00d6732f7f80fd361a42e8d938c303e2497f8022877a3816`
* **Included ABIs**: Universal APK (`arm64-v8a`, `armeabi-v7a`, `x86_64`)
* **Default API Base URL**: `http://122.179.131.232:9015` (Auto LAN mode off by default)
* **Previous Backend-Served Copy**: [`releases/ocr_to_excel.apk`](../releases/ocr_to_excel.apk) (from Dec 2, 2026 until copied over)
* **Signing**: Debug signing key configured for testing/sideloading.

### Installing via ADB
```powershell
adb install -r "build\app\outputs\flutter-apk\app-release.apk"
```
*(Note: When upgrading over an earlier APK that saved another server IP in `SharedPreferences`, uninstall first or clear app storage so the `http://122.179.131.232:9015` default takes effect cleanly.)*

### Android Static Analysis & Tests
```powershell
flutter analyze lib/services/app_config_service.dart lib/models/batch_item.dart lib/services/excel_service.dart lib/views/screens/edit_bilty_screen.dart lib/views/widgets/date_picker_field_helper.dart test/app_config_service_test.dart test/save_verify_and_field_fixes_test.dart
flutter test test/app_config_service_test.dart test/save_verify_and_field_fixes_test.dart test/four_requirements_flutter_test.dart test/home_screen_test.dart
```
Or run all tests (11 Python + 44 Flutter test files) via the root runner:
```powershell
.venv\Scripts\python.exe run_tests.py
```
* [`test/app_config_service_test.dart`](../test/app_config_service_test.dart): Verifies default base URL `http://122.179.131.232:9015` with Auto mode off on fresh startup, explicit `Auto-Detect Wi-Fi` (`enableAutoModeAndDiscover()`), and manual server URL precedence.
* [`test/save_verify_and_field_fixes_test.dart`](../test/save_verify_and_field_fixes_test.dart): Verifies partial Save & Verify value preservation, selective red error highlighting, optional `Consignee GSTIN`/`OrderNo`/`OrderDate`, mandatory `ShipmentNo`/`Description of Goods *`/`Loading Start date *`/`LoadingTime`, compact 24-hour (`HH:MM`) clock picker (`Hour 00–23`, `Minute 00–59`, preview, `Save`/`Cancel`, keyboard/small-screen avoidance), native `TimeCellValue` (`hh:mm`) & 58-column `.xlsx` export, and strict `Valid Upto` vs Driver DL separation inside the Tab 4 expandable `E-Way Bill & Invoice Details` card.
* [`test/ewaybill_integration_test.dart`](../test/ewaybill_integration_test.dart): Verifies `BatchItem`/`ExtractionResult` backward compatibility (`ewaybill_items`, separated row `computeItemsTotalValgoods`, `splitValgoodsList`, `sanitizeEwbValidUptoOrList`), 58-column multi-EWB & stale-alias `.xlsx` export preserving order, repeated dates, canonical-key precedence, location suffix stripping, and separated `ValueOfGoods` alongside native single dates, dynamic green borders from backend `updated_fields` (including location/vehicle fields, manual edit mirror persistence across local & cloud save/reopen, and multi-EWB conflict OCR restoration + manual protection), zero extra legacy key injection in `_syncSharedFieldAliases`, red mandatory border priority, `ewaybillno` change invalidation, collapsible/expandable multi-EWB table (with empty manual row fallback when no EWB exists, without add/delete buttons, Cargo Details duplicate Invoice Value removal, or summary footer, with calendar pickers, per-row claymorphism `Fetch`/`Retry`, `Loading...` indicator, 3-try `Blocked` gate without loops, disposed `_EwbRowControllers`), expired/cancelled warning display and preserved OCR values without clutter badges, offline status, and responsive `EditBiltyScreen` layout at `600px` and `360px` widths without overflow.

---

### Recent Android Updates (December 11, 2026)
* **Expired Session Guard**: [`lib/main.dart`](../lib/main.dart) passes `loadSavedSessionOnInit: false` to `BatchProcessingController`, and `_loadSavedSession()` guards against expired/token-backed preloads so [`LoginScreen._checkExistingSession()`](../lib/views/login_screen.dart) validates the 24-hour session before loading cached data or calling `hydrateFromCloud()`. [`clearExpiredSessionMemory()`](../lib/state/batch_controller.dart) clears in-memory session state on expiry without deleting saved LR caches.
* **Verified LR Cancel Fix**: [`EditBiltyScreen`](../lib/views/screens/edit_bilty_screen.dart) uses `_applyCancelAndPop()` / `_handleCancelPressed()` so cancelling an already-verified LR restores the original verified `BatchItem` instead of setting `is_cancelled` / `pending_verification`.
* **Authenticated Image Previews**: [`AppConfigService.buildAuthHeaders()`](../lib/services/app_config_service.dart) supplies `Authorization: Bearer <token>` synced via `BatchProcessingController` to all `Image.network` and `NetworkImage` preview callers ([`billing_image_viewer.dart`](../lib/views/widgets/billing_image_viewer.dart), [`image_queue_card.dart`](../lib/views/widgets/image_queue_card.dart), [`edit_bilty_screen.dart`](../lib/views/screens/edit_bilty_screen.dart), [`home_screen.dart`](../lib/views/home_screen.dart)).
* **Local USB Testing Build (Dec 11, 2026)**: Built `build/app/outputs/flutter-apk/app-release.apk` (`115.1 MB`) with `--dart-define=ENV_MODE=local --dart-define=SERVER_URL=http://127.0.0.1:8000` for WSL2 USB testing via `adb reverse tcp:8000 tcp:8000`.
