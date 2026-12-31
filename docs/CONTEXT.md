# OCR to Excel: Project Context & Complete System Guide
> **Latest System Update: December 26, 2026** — Reflects the unified **58-column [`Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx`](Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx)** schema across Backend, Web, and Flutter Android (adding columns `BA–BF`: `ExpectedDeliveryDate`, `Reference`, `ShipmentNo`, `OrderNo`, `OrderDate`, `LoadingTime`; native Excel `dd-mm-yyyy` date cells and `hh:mm` time cells), **24-hour (`HH:MM`) Combined Text Input + Compact Clock Picker** for `LoadingTime` (zero `AM/PM`), 17 mandatory BNF verification fields (`ShipmentNo`, `LoadingStartDate`, `LoadingTime`, `Goods` mandatory; `ConsigneeGST`, `OrderNo`, `OrderDate` optional), Save & Verify input preservation, Web-only rules (`Customer="Global Marketing"` default for Unicharm LRs via `client_source="web"`, `Branch` lookup from `BookingCounterMast.xlsx`, blank `CustomerRefcode`/`staxpaidby`/`DeliveryType`), disabled `driver_master.json` auto-fill, Android default test server URL `http://122.179.131.232:9015` (Auto LAN mode off by default), unified root [`run_tests.py`](../run_tests.py) runner, strict user data isolation, and **`fix/main/add_department_configuration`** (customer-based department grouping/filtering and verified LR persistence fix).

---

## 1. Project Overview & Philosophy

**OCR to Excel** is a dual-component logistics document extraction and audit platform engineered for **Box N Freight (BNF)**. It automates the ingestion of physical, scanned, photographed, and multi-page PDF consignment notes (bilty documents), extracts logistics data into the standardized **58-column Microsoft Excel format ([`docs/Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx`](Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx))** across Backend, Web, and Android, maintains an audit lifecycle trail, and supports soft deletion with a recycle bin.

### Dedicated Component Documentation
* **Web Component Guide**: [`web_context.md`](web_context.md) — Browser-based single-page studio (`backend/static/index.html`), 58-column preview/export rules, compact 24-hour (`HH:MM`) Loading Time picker, Web-only Unicharm `"Global Marketing"` customer rule, SheetJS/Tesseract.js fallbacks, and web endpoints.
* **Android Mobile App Guide**: [`android_context.md`](android_context.md) — Flutter mobile application (`lib/`), dual-engine ML Kit fallback, compact 24-hour (`HH:MM`) Loading Time dialog, default test server URL (`http://122.179.131.232:9015`), and release APK builds.
* **Customer Format Matrix & Prompts**: [`Customer_LR_formats.md`](Customer_LR_formats.md), [`customer_scan_prompt.md`](customer_scan_prompt.md), [`himalaya_context.md`](himalaya_context.md), [`patanjali_context.md`](patanjali_context.md).
* **Original Flutter v1 Roadmap**: [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md) — Initial offline ML Kit 4-layer architecture notes.

### Core Architectural Pillars
1. **Dual-Component Architecture**: A single-page **Web Studio** ([`backend/static/index.html`](../backend/static/index.html)) and a **Flutter Android app** ([`lib/`](../lib/)) share the FastAPI backend ([`backend/main.py`](../backend/main.py)) and unified **58-column** BNF schema while preserving client-specific extraction & export isolation (`client_source="web"` / `web_mode=True` vs. Android `web_mode=False`).
2. **Centralized Server URL & Discovery ([`AppConfigService`](../lib/services/app_config_service.dart))**: The Flutter client defaults to `http://122.179.131.232:9015` (with Auto LAN mode off by default so fresh launches connect directly without LAN hijacking), while supporting manual Server URL saves (`SharedPreferences`), explicit `Auto-Detect Wi-Fi` discovery (`UDP 8001` / `/24` HTTP port `8000`), and `GET /api/config` / `ENV_MODE` overrides (`server_config.json`).
3. **Genuine LR Validation & Single-Call Multi-LR Check**: Backend validation runs a single Gemini API call with `page_lr_entries` per-page auditing alongside text-layer checks, enforcing consignment markers, LR numbers, page limits (max 15 pages), and multi-LR rejection (`INVALID_LR`, `MULTIPLE_LRS`, `PAGE_LIMIT_EXCEEDED`), discarding invalid documents from history.
4. **Hybrid Server + On-Device OCR Fallback**: Primary extraction uses Google Gemini (`MODEL_NAME` env `GEMINI_MODEL`, defaulting to `gemini-3.5-flash-lite`) on `POST /extract-handwriting`, with PDF pages rendered at `120 DPI` (`_select_gemini_pages_for_pdf` filtering blanks/capping high-signal pages) and automatic client-side fallback (Google ML Kit on Android, Tesseract.js on Web) when the server is unreachable.
5. **Master Data Single Source of Truth (`docs/*.xlsx`)**:
   * [`docs/Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx`](Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx) — Canonical **58-column** export header schema & primary downloadable template (`/download-template`).
   * [`docs/LR_Format.xlsx`](LR_Format.xlsx) — Legacy template fallback in `docs/`.
   * [`docs/ManiFest.xlsx`](ManiFest.xlsx) — 45 customer/department rows (16 customer accounts, 3 `INACTIVE`) and GSTIN mappings.
   * [`docs/BookingCounterMast.xlsx`](BookingCounterMast.xlsx) — 30 booking counters (`Counter Name` → `Branch Name`).
   * [`docs/GoodsMaster.xlsx`](GoodsMaster.xlsx) — 2,789 commodity entries (2,776 active `Active == 'Y'`).
   * [`docs/VehicleTypeMaster.xlsx`](VehicleTypeMaster.xlsx) — 154 vehicle type definitions.
6. **Driver Auto-Fill Disabled During OCR/Edit**: Auto-populating driver credentials from `driver_master.json` during extraction or form load is explicitly **disabled** in [`backend/main.py`](../backend/main.py), [`backend/static/index.html`](../backend/static/index.html) (`autoFetchAndFillMasterDriverWeb()`), and Android (`MasterDataService.lookupDriver` unused on OCR/Edit). Missing driver fields remain empty (`""`) unless present in the document dossier or entered manually (while `/api/master/driver` and `/api/master/register-driver` endpoints remain available).
7. **Multi-Page & Compliance Document Scraping**: Ingests multi-page PDFs/combined uploads (Bilty + Tax Invoice + E-Way Bill + RC Form 23A + DL + PAN + Seal photo) with labeled page/file boundaries.
8. **Audit Trail & Export Lifecycle**: Tracks versions, user details, ISO timestamps, field-level diffs, and 30-day auto-purge via `file_lifecycle_service.py` and `audit_snapshot.py`. Audit Excel workbooks include `Sheet1` and `History`.
9. **Strict User Data Isolation & Payload Optimization**: Endpoints (`/api/previous-uploads`, `/api/user-cloud-storage`, `/api/export-audit/history`) isolate records by normalized 10-digit mobile number / user ID and strip heavy base64 images from JSON persistence.

---

## 2. End-to-End System Architecture

```mermaid
flowchart TD
    subgraph Intake & Configuration
        A["Intake: Web Drag-Drop/Camera/PDF (client_source='web') OR Android Camera/Gallery"]
        RC["AppConfigService (Default: http://122.179.131.232:9015 / Manual / Auto-Detect Wi-Fi)"] ==> SVR["FastAPI Backend (backend/main.py)"]
        A --> SVR
    end

    subgraph Authentication & Isolation
        SVR --> B["Auth: Mobile + Name + Session Token / OTP"]
        B --> ISO["User Isolation (Normalized Mobile / User ID)"]
    end

    subgraph OCR Ingestion & Master Validation
        ISO --> E{"Backend Reachable?"}
        E -- "Yes (Online)" --> F1["POST /extract-handwriting (Gemini Vision, Single-Call 120 DPI)"]
        E -- "No (Offline)" --> F2["On-Device Fallback (ML Kit / Tesseract.js)"]
        F1 --> VAL{"LR Authenticity, page_lr_entries & Page Check"}
        VAL -- "Invalid / Multi-LR / >15p" --> REJ["Reject (INVALID_LR / MULTIPLE_LRS / PAGE_LIMIT_EXCEEDED)"]
        VAL -- "Genuine LR" --> MD["Master Lookup: ManiFest.xlsx, BookingCounterMast.xlsx, GoodsMaster.xlsx"]
        F2 --> MD
    end

    subgraph Processing & Export
        MD --> M["Unified 58-Col BNF Schema (Customer_Master_GTInfiniti__5_)\nNative Dates (dd-mm-yyyy) + 24h LoadingTime (hh:mm)"]
        M --> W{"client_source == 'web'?"}
        W -- "Yes (Web)" --> W1["Unicharm Customer = 'Global Marketing'\nBranch = BookingCounterMast Branch Name\nCountername intact\nCustomerRefcode / staxpaidby / DeliveryType = Blank"]
        W -- "No (Android / Default)" --> W2["Android 58-Col Parity & Defaults\n(Unicharm = 'UNICHARM INDIA PVT. LTD.')"]
        W1 --> X["Dual Exports + Audit Registry + 30-Day Retention"]
        W2 --> X
    end
```

---

## 3. Standard 58-Column BNF Schema (`Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx`)

The Backend (`LR_FORMAT_58_HEADERS`, with compatibility aliases `LR_FORMAT_52_HEADERS`, `LR_FORMAT_49_HEADERS`, `GR_BNF_58_HEADERS`, `GR_BNF_52_HEADERS`, `GR_BNF_49_HEADERS`, `GR_BNF_50_HEADERS` in `backend/main.py` and `backend/audit_snapshot.py`), Web Studio (`BNF_49_COLUMNS` / `BNF_52_COLUMNS` / `BNF_58_COLUMNS` in `backend/static/index.html`), and Flutter mobile client (`ExcelService.lrFormat58Headers` / `lrFormat52Headers` / `lrFormat49Headers` in `lib/services/excel_service.dart` + `DocumentSchema.grBnf` in `lib/config/document_schema.dart`) all export the **58 columns (`A–BF`)** defined in [`docs/Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx`](Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx) (zero asterisks in exported Excel headers; `BNF LR No` permanently removed).

| Index (Col) | Export Header | Data Source / Mapping Notes |
|:---:|:---|:---|
| 0 (`A`) | `Branch` | **Web (`client_source="web"`)**: Resolved `Branch Name` from `docs/BookingCounterMast.xlsx` matching `Countername` (blank if no Counter). **Android/Default**: Resolved `Branch Name` for Counter or `branchrefcode` / `branch`. |
| 1 (`B`) | `GrNo` | Mandatory primary Consignment / LR Number (`grno (*)` / `LR No *`). |
| 2 (`C`) | `GrDate` | Mandatory Consignment / Bilty booking date (native Excel date, `dd-mm-yyyy`). |
| 3 (`D`) | `GrType` | Payment term (`TBB`, `PAID`, `TO PAY`). |
| 4 (`E`) | `Customer` | Mandatory billed corporate customer name (`Customer Name *`). **Web (`client_source="web"`)**: Unicharm LRs (`Unicharm`/`Vuicharm`/`Uvicharm`/`Micharm`) default to `"Global Marketing"` (while preserving explicit non-Unicharm manual edits and keeping `Consignor` intact). **Android/Default**: `"UNICHARM INDIA PVT. LTD."`. |
| 5 (`F`) | `CustomerDepartment` | Exact department string from `docs/ManiFest.xlsx` (`Depatment Name`; optional unless entered). |
| 6 (`G`) | `Countername` | Exact `Counter Name` from Column 1 of `docs/BookingCounterMast.xlsx` (mandatory on Save & Verify; never overwritten by `Branch`). |
| 7 (`H`) | `TransitDays` | Integer day difference between `GrDate` and sanitized E-Way `ValidUpto`, or manual user entry (blank if unavailable). |
| 8 (`I`) | `Origen` | Origin station / city (`orgrefcode`). |
| 9 (`J`) | `Destination` | Destination station / city (`destrefcode`). |
| 10 (`K`) | `PickupPoint` | Pickup location (`PickupPoint`, defaults from `Origen` / `orgrefcode`). |
| 11 (`L`) | `DeliveryPoint` | Delivery location (`DeliveryPoint`, defaults from `Destination` / `destrefcode`). |
| 12 (`M`) | `Consignor` | Mandatory Consignor name & address (`cngr *`). |
| 13 (`N`) | `ConsignorGST` | Mandatory space-free 15-character Consignor GSTIN (`cngrgstno *`). |
| 14 (`O`) | `Consignee` | Mandatory Consignee name & address (`cnge *`). |
| 15 (`P`) | `ConsigneeGST` | **Optional** Consignee GSTIN (`cngegstno *`; 15-character format-validated only when non-empty). |
| 16 (`Q`) | `ProductName` | Mandatory Product Type (`Surface-FTL`, `Surface-PTL`, `Global-TT`, `Global-MT`, `AIR`; kept separate from `productcode`). |
| 17 (`R`) | `Packing` | Packaging unit — **permanently forced to `"Box"`** on Backend & Web (`PERMANENT_PACKING_VALUE = "Box"`, overriding OCR/saved values; `PCS` count untouched). Android `lib/` unchanged. |
| 18 (`S`) | `PMark` | Private mark / seal code (cleared blank by default in export mapping). |
| 19 (`T`) | `Goods` | **Mandatory** commodity description (validated/filtered against active `GoodsMaster.xlsx` entries, with `_goods_manual` flag preserving manual entries). |
| 20 (`U`) | `VehicleNo` | Mandatory vehicle registration number (`Vehicle No *`). |
| 21 (`V`) | `VehicleTypeName` | Mandatory vehicle body/type (`Vehicle Type *`, `VehicleTypeMaster.xlsx`). |
| 22 (`W`) | `DriverName` | Mandatory driver name (only if present in document or entered manually; `driver_master.json` auto-fill disabled). |
| 23 (`X`) | `DriverMobileNo` | Mandatory driver 10-digit phone. |
| 24 (`Y`) | `DrivingLicenseNo` | Mandatory commercial driving licence number. |
| 25 (`Z`) | `DrivingValidUpto` | Mandatory driving licence transport validity date (native Excel date `dd-mm-yyyy`, strictly decoupled from E-Way `ValidUpto`). |
| 26 (`AA`) | `LoadingStartDate` | **Mandatory** dispatch / loading date (native Excel date `dd-mm-yyyy`; defaults from `GrDate` unless manually overridden; shown alongside `LoadingTime` in Cargo Details). |
| 27 (`AB`) | `Freight` | Mandatory manual freight charge (validated non-empty before export). |
| 28 (`AC`) | `OtherAmount` | Other charges (`oamount`; defaults to `0.0` / `0.00`, never copied from `valgoods`). |
| 29 (`AD`) | `CGST` | Central GST (`0` / `0.00` for FTL). |
| 30 (`AE`) | `SGST` | State GST (`0` / `0.00` for FTL). |
| 31 (`AF`) | `IGST` | Always output as `0.00`. |
| 32 (`AG`) | `Received` | Received amount (`0` if absent). |
| 33 (`AH`) | `Advance` | Driver advance (`0` if absent). |
| 34 (`AI`) | `CollectionBranch` | Collection station (`collectionstncode`, defaults from origin/destination). |
| 35 (`AJ`) | `FTL` | Load type (`FTL`, `LTL`, `Y`, `N`). |
| 36 (`AK`) | `PCS` | Package count (`pckgs`). |
| 37 (`AL`) | `OrderWeight` | Order weight if specified. |
| 38 (`AM`) | `ActualWeight` | Actual weight in KG (`aweight`). |
| 39 (`AN`) | `ChargableWeight` | Charged weight in KG (`cweight`). |
| 40 (`AO`) | `ContractWeight` | Contract weight if specified. |
| 41 (`AP`) | `ExtraMt` | Extra metric tons if specified. |
| 42 (`AQ`) | `CustomerRefcode` | **Web (`client_source="web"`)**: Always empty (`None`/blank). **Android/Default**: `custrefcode` (defaults to `CM001`). |
| 43 (`AR`) | `staxpaidby` | **Web (`client_source="web"`)**: Always empty (`None`/blank). **Android/Default**: `C` / `E` / `T`. |
| 44 (`AS`) | `DeliveryType` | **Web (`client_source="web"`)**: Always empty (`None`/blank). **Android/Default**: `D` / `G`. |
| 45 (`AT`) | `EwayBillNo` | 12-digit GST E-Way Bill number. |
| 46 (`AU`) | `EwayBillDate` | E-Way Bill issue date (native Excel date `dd-mm-yyyy`, defaults from `GrDate`). |
| 47 (`AV`) | `ValidUpto` | E-Way Bill validity expiry date (native Excel date `dd-mm-yyyy`; strictly calendar-validated, decoupled from `DrivingValidUpto`). |
| 48 (`AW`) | `InvoiceNo` | Commercial invoice number. |
| 49 (`AX`) | `InvoieDate` | Commercial invoice date (native Excel date `dd-mm-yyyy`). |
| 50 (`AY`) | `ValueOfGoods` | Declared goods value (`valgoods`). |
| 51 (`AZ`) | `viaborder` | Transit border checkpoint if applicable. |
| 52 (`BA`) | `ExpectedDeliveryDate` | Optional expected delivery date (auto-calculated from `LoadingStartDate`/`GrDate` + `TransitDays` unless manually edited; native Excel date `dd-mm-yyyy`). |
| 53 (`BB`) | `Reference` | Optional reference identifier (in Consignor / Consignee tab). |
| 54 (`BC`) | `ShipmentNo` | **Mandatory** shipment number (`ShipmentNo`; in Consignor / Consignee tab). |
| 55 (`BD`) | `OrderNo` | **Optional** order number (in Cargo Details tab). |
| 56 (`BE`) | `OrderDate` | **Optional** order date (native Excel date `dd-mm-yyyy`; in Cargo Details tab). |
| 57 (`BF`) | `LoadingTime` | **Mandatory** 24-hour dispatch time (`HH:MM`, hours `00–23`, minutes `00–59`, no `AM/PM`); exported as native Excel time value with `hh:mm` display format. |

---

## 4. Master Data Integration (`docs/*.xlsx`)

1. **Customer & Department Manifest ([`docs/ManiFest.xlsx`](ManiFest.xlsx))**:
   * Contains **45** department records across **16** customer names (`HIMALAYA WELLNESS COMPANY`, `PATANJALI PARIVAHAN PRIVATE LIMITED` / Indore / Bhopal / Jalna, `GLOBAL MARKETING` / `GLOBAL MARKETING REYN`, `GOLD PLUS FLOAT GLASS PRIVATE LIMITED`, `INDRA HOSIERY MILLS`, `VESCO CYCLE`, `HI TECH INTERNATIONAL`, `MONTE CARLO FASHIONS LIMITED`, `UM ORTHOTICS PRIVATE LIMITED`, `SHREE CIMENT`; 3 rows carry `Status = INACTIVE`).
   * Used for strict department validation (`validate_department_exact`), Origin-City department auto-detection (`auto_detect_department`), and party GSTIN lookup (`_match_party_gst`). Note: `"Global Marketing"` (the Web default for Unicharm LRs) maps case-insensitively to `GLOBAL MARKETING` departments (`GLOBAL-BANGLORE`, `GLOBAL-PUNJAB`, `GLOBAL-CHENNAI`, `GLOBAL-MH`, `GLOBAL-DEL`).
2. **Booking Counters Master ([`docs/BookingCounterMast.xlsx`](BookingCounterMast.xlsx))**:
   * Contains **30** counter records (`Counter Name` → `Branch Name`, IDs `1..30`, including numeric counter `1` → `NAGPUR_1`).
   * Used for strict counter validation (`validate_counter_exact`), Origin-City counter detection (`auto_detect_counter`), `/api/master/counters`, and `Branch` resolution (`get_branch_name_for_counter` / `getBranchNameForCounterWeb` / `MasterDataService.getBranchNameForCounter`).
3. **Goods Master ([`docs/GoodsMaster.xlsx`](GoodsMaster.xlsx))**:
   * Contains **2,789** rows (**2,776** active `Active == 'Y'`) served by `/api/master/goods-master` & `/api/master/goods` and used to validate/filter `Goods` in backend post-processing (`canonicalize_extracted_data`).
4. **Vehicle Type Master ([`docs/VehicleTypeMaster.xlsx`](VehicleTypeMaster.xlsx))**:
   * Contains **154** vehicle type rows (153 unique `Type Name` values) served by `/api/master/vehicle-types`.
5. **Driver Registry ([`backend/data/driver_master.json`](../backend/data/driver_master.json))**:
   * Exposed via `/api/master/driver` and `/api/master/register-driver`; automatic OCR/form population from this registry is **disabled** so absent driver details remain blank for manual verification.

---

## 5. FastAPI Backend Endpoints Reference ([`backend/main.py`](../backend/main.py))

| Endpoint | Method | Payload / Params | Description |
|---|:---:|---|---|
| `/` & `/web` | `GET` | None | Serves [`backend/static/index.html`](../backend/static/index.html) with automatic `?v=<hash>` asset rewriting, `window.__APP_VERSION__`, `X-App-Version`, `ETag` (`304 Not Modified` when unchanged), and `Cache-Control: no-cache`. |
| `/static/{file_path}` | `GET` | Optional query: `v` | Serves static assets with `ETag` (`304 Not Modified` when unchanged), `X-App-Version`, and `Cache-Control: no-cache` (traversal-protected). |
| `/api/version` | `GET` | None | Returns automatic frontend build version (`version`) and per-asset hashes (`assets`) with `no-store`. |
| `/api/health` | `GET` | None | Healthcheck reporting status, model, `app_version`, and endpoints. |
| `/api/config` | `GET` | None | Serves centralized remote config (`server_config.json` / environment). |
| `/download-apk` | `GET` | None | Streams Android release APK (`releases/ocr_to_excel.apk`). |
| `/download-template` & `/api/template/download` | `GET` | None | Streams `docs/Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx` (58-column template, fallback: `docs/LR_Format.xlsx`). |
| `/extract-handwriting` | `POST` | `multipart/form-data`: `file`/`files`, `client_source`, user fields | Color classification, Gemini Vision OCR (`120 DPI`), LR validation, `client_source="web"` Unicharm→`"Global Marketing"` normalization, and field mapping. |
| `/api/assemble-pdf` | `POST` | `multipart/form-data` images/PDFs | Combines multi-file uploads into a single PDF dossier. |
| `/generate-excel` | `POST` | `ExcelExportRequest` (`client_source`) | Streams **58-col** `.xlsx` workbook (accepts `client_source="web"` for Web export rules) with native `dd-mm-yyyy` dates & `hh:mm` time cells. |
| `/api/auth/login`, `/send-otp`, `/verify-otp`, `/me`, `/logout` | `POST`/`GET` | JSON / Bearer token | User authentication and token sessions. |
| `/api/master/manifest` & `/parties` | `GET` | None | Customer/department mappings and GSTINs from `ManiFest.xlsx`. |
| `/api/master/counters` | `GET` | None | Counter list and `(counter_name, branch_name)` records from `BookingCounterMast.xlsx`. |
| `/api/master/vehicle-types` | `GET` | None | Vehicle types from `VehicleTypeMaster.xlsx`. |
| `/api/master/goods-master` & `/goods` | `GET` | None | Active commodity records from `GoodsMaster.xlsx`. |
| `/api/master/driver` & `/register-driver` | `GET`/`POST` | `vehicle_no` / JSON | Driver registry lookup and registration endpoints. |
| `/api/export-excel-meta` | `POST` | JSON docs (`client_source`) | Generates 58-col user `.xlsx` + backend audit `.xlsx` (`web_mode=True` when `client_source="web"`). |
| `/api/download-export/{filename}` | `GET` | Path: `filename` | Downloads user `.xlsx` export. |
| `/api/download-audit-export/{filename}` | `GET` | Path: `filename` | Downloads backend audit `.xlsx` copy. |
| `/api/export-audit/snapshot/{export_id}` | `GET` | Path: `export_id` | Retrieves export audit snapshot metadata (58-col snapshot with 24h `HH:MM` `_format_snapshot_time`). |
| `/api/export-audit/history` | `GET` | Query: `mobile`, `session_token` | User-isolated export history (30-day retention). |
| `/api/export-audit/{target}` & `/delete` | `DELETE`/`POST` | Path / JSON | Deletes an export audit entry and its files. |
| `/api/export-audit/download-all` | `GET` | Query: `mobile`, `client_source` | Consolidated 58-col `.xlsx` of user's past exports. |
| `/api/export-audit/cleanup-expired` | `POST` | None | Purges expired files and audit records older than 30 days. |
| `/api/previous-uploads`, `/delete`, `/clear-all` | `GET`/`POST` | User mobile / token | User-isolated upload history management. |
| `/api/user-cloud-storage/*` | `GET`/`POST` | User mobile / token | User-isolated active batch and upload history persistence (`save-batch`, `clear-all`, `delete-lr`, `delete-upload-history`, `undismiss-upload`). |
| `/api/files/*` | `GET`/`POST` | `file_id`, `version` | Lifecycle metadata, soft-deleted Recycle Bin, version restore, and preview snapshots. |

---

## 6. Key Project Directories & Files

```text
ocr_to_excel/
├── lib/                                  # Flutter app (48 Dart test files in test/)
│   ├── config/document_schema.dart       # Schema definitions (grStock, grBnf 58-col, invoice, receipt, etc.)
│   ├── models/                           # batch_item.dart (17 mandatoryKeys, 24h LoadingTime), extraction_result.dart, ocr_word.dart
│   ├── services/                         # app_config_service (default http://122.179.131.232:9015), gemini_backend_service, excel_service (58-col + native dates/hh:mm times), master_data_service, file_lifecycle_service, ocr_service, user_cloud_service
│   ├── state/batch_controller.dart
│   └── views/                            # Screens (edit_bilty_screen, customization_driver_screen, etc.) & widgets (date_picker_field_helper compact 24h time picker, inline_searchable_dropdown_field, step_indicator_bar)
├── backend/
│   ├── main.py                           # FastAPI app, OCR pipeline, /api/ewaybill/lookup, master loaders & 58-col Excel generator
│   ├── services/easywaybill_service.py   # Dynamic Easy Way Bill auth/JWT session cache & direct-overwrite OCR enrichment
│   ├── auth_service.py                   # OTP & token session store
│   ├── user_cloud_service.py             # Per-user cloud DB (backend/data/cloud_db/)
│   ├── file_lifecycle_service.py         # Version vault & SHA-256 registry
│   ├── audit_snapshot.py                 # Audit log, 58-col snapshots & 30-day purge
│   ├── network_server.py                 # LAN pairing helper
│   ├── static/index.html                 # Web Studio SPA (58-col schema, 24h HH:MM LoadingTime picker)
│   ├── data/                             # driver_master.json, users.json, sessions.json, cloud_db/
│   ├── export/                           # upload_LR/, snapshots_excel/, metadata/
│   └── test_*.py                         # 15 backend Python test scripts
├── docs/                                 # Context guides, prompt specs, 6 master/template .xlsx files (Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx), sample dossiers
├── run_tests.py                          # Unified root test runner executing all 15 Python + 48 Flutter test files
├── app-release.apk                       # Latest universal release APK (built Dec 4, 2026; mirrors build/app/outputs/flutter-apk/app-release.apk)
├── releases/ocr_to_excel.apk             # Previous APK served by /download-apk (Dec 2, 2026 until manually synced)
├── scripts/                              # search_files.py, manage_users.py, sync_exports.ps1
└── main.py, run_server.bat, server_config.json
```

---

## 7. Operational Guidelines & Safety Constraints

1. **Server Process Safety**: Do not run `backend/main.py` directly inside blocking tool calls (starts an indefinite Uvicorn HTTP server). Use `run_server.bat` or `python main.py` in a dedicated terminal.
2. **Preserve `docs/*.xlsx` Runtime Sources**: `Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx`, `LR_Format.xlsx`, `ManiFest.xlsx`, `BookingCounterMast.xlsx`, `GoodsMaster.xlsx`, and `VehicleTypeMaster.xlsx` are read at runtime by `backend/main.py`; keep their paths and column contracts aligned with `MasterDataService` and backend tests.
3. **Web vs. Android Export & Extraction Isolation**: Web-only rules (Unicharm default `Customer = "Global Marketing"`; `Branch` mapped from `BookingCounterMast.xlsx` via Counter; `CustomerRefcode`, `staxpaidby`, and `DeliveryType` always empty) must stay scoped via `client_source="web"` (`is_web=True` / `web_mode=True`) so Android (`lib/` and non-web backend callers) remains unbroken.
4. **Preserve `Countername` & `Consignor` Integrity**: Always keep `Countername` (`Counter`) as the exact `Counter Name` from Column 1 of `BookingCounterMast.xlsx` (never overwrite with `Branch Name`), and keep `Consignor` (`cngr *`) intact from the document even when `Customer` defaults to `"Global Marketing"` on Web Unicharm LRs.
5. **Strict 24-Hour `LoadingTime` Standard (`HH:MM`)**: `LoadingTime` (Column `BF`, index `57`) accepts only 24-hour `HH:MM` (`00–23`, `00–59`), rejects `AM`/`PM` and incomplete/out-of-range strings, stays mandatory before `Save & Verify` / export without clearing user inputs on error, and writes native Excel time cells formatted as `hh:mm`.
6. **Strict User Data Isolation**: All history, previous upload, and cloud DB queries must filter strictly by authenticated user mobile / ID.
7. **No Unauthorized Code Changes**: Never modify code or master files outside explicitly approved scope.

---

## 8. Dynamic Easy Way Bill API Integration (`backend/services/easywaybill_service.py`)

* **Read-Only Multi-EWB Enrichment Flow (Live Primary + Conditional Fallback + Fair Round-Robin Semaphore 12)**: After Gemini OCR extracts and canonicalizes fields in `/extract-handwriting` (using `MULTI_DOCUMENT_CONSIGNMENT_RULE` Type 1 Normal EWB, Type 2 Consolidated EWB `Item Details`, Type 3 LR/Bilty handwritten/printed EWB, and Type 4 LR/Consignment Note `INVOICE DETAILS` table rules while ignoring Section 1 Consolidated EWB No., summary rows, and never guessing stamp-obscured/faint partial digits), `easywaybill_service.enrich_ocr_result()` extracts ordered unique 12-digit numbers (`extract_ewaybill_numbers`), reuses or refreshes a single dynamic session (`POST /auth/initlogin` -> `POST /auth/completelogin` with lowercase `orgid` -> `GET /org/getbusiness`), always calls **primary** `GET /ewb/refreshEwb?ewbNo=...&gstin=...` (`data_source="live_nic"`) concurrently across E-Way Bills bounded by `EWAYBILL_MAX_CONCURRENT_REQUESTS=12` (`RoundRobinSemaphore(12)`, which schedules waiting E-Way Bill lookups in fair round-robin turns across concurrent users / LR batches so a large multi-EWB upload cannot block other users), and conditionally calls **fallback** `GET /ewb/data?ewbNo=...&gstin=...` (`data_source="cached_db"`) at most once per EWB ONLY on eligible upstream retrieval failures (`nic_error` / code `357`, `not_found`, `server_error`, `timeout`, `network_error`; never on `cancelled_ewb`/code `343`, `invalid_number`/codes `301`/`344`/`395`, `auth_error`/codes `105`/`106`/`238`, `access_denied`, or `rate_limited`/code `658`/HTTP `429`). Verifies returned `ewbNo`, supports `toTrdName` -> `shipToTradeName` and `ewbDate` -> `ewayBillDate` fallbacks, and returns per-row `ewaybill_enrichment.ewaybill_items` (`ewaybill_no`, `invoice_no`, `invoice_date`, `valid_upto`, `invoice_value`, `status`, `message`, `updated_fields`, `api_field_values`, `ocr_field_values`, `verification`, `data_source`, `fallback_used`, `ewb_doc_status`, `is_cancelled`, `is_expired`, `validity_warning`). Never calls `/cewb/ext`.
* **Session, Concurrency, Audit & Token Management**: Decodes the final JWT `exp` claim dynamically in UTC, stores `{token, org_id, gstin, expires_at}` in an async-locked + file-locked cache (`.ewb_session_cache.json`), renews proactively using `EWAYBILL_REFRESH_MARGIN_SECONDS` (`300s`), performs at most one auth-refresh retry per primary lookup on HTTP `401` or token-expired codes `105`/`106`/`238`, respects `Retry-After` on rate limiting without retry storms, and triggers `EWAYBILL_AUTH_COOLDOWN_SECONDS` (`30s`) cooldown after 3 consecutive auth failures. Logs endpoint, role (`primary`/`fallback`), processing time (`ms`), HTTP/API status, error codes, auth renewal events, per-row verification summaries, and manual override events without ever logging credentials, JWT tokens, Authorization headers, or raw E-Way Bill payloads.
* **Direct-Overwrite, Locations/Vehicle Selection, OCR Verification, Warnings & 58-Col Excel Rules**: Captures pre-overwrite aligned `ocr_field_values` per EWB before populating valid API fields directly (`cngr *` from `fromTrdName`, `cnge *` from `toTrdName`/`shipToTradeName`, GSTINs, `ewaybilldt`, `orgrefcode`/`PickupPoint` from `fromPlace`, `destrefcode`/`DeliveryPoint` from `toPlace` resolved against master data without hardcoding city names, `Vehicle No *`, `ewaybillno`, `invoiceno`, `invoiedt`, `Valid Upto`, per-row comma-separated `valgoods` when multiple E-Way Bills exist), preserving aligned OCR row values (and never copying combined `valgoods` totals into individual rows) when the API fails or omits fields. `Vehicle No *` dynamically selects the latest reliable, non-cancelled road entry from `vehicleDetails` (or top-level `vehicleNo` when history is absent), verified against `EasyWayBill_API_Doc_Dev_V18.0.pdf` (`transMode` `1` Road / `5` In Transit, and `reasonCode == "4"` = `First Time` on Road rather than In Transit), never letting an outdated top-level `vehicleNo` override newer cleared/replaced history or falling back across cleared records. `Customer Name *`, `collectionstncode`, `Depatment Name`, `Counter`, `Branch`, `Transit Days`, and `ExpectedDeliveryDate` retain their existing business rules without unauthorized E-Way Bill overwrites. When multiple E-Way Bills have conflicting shared field values on initial batch lookup or when an initially failed E-Way Bill row succeeds on retry with conflicting values across successful rows (`ewaybill_items[].api_field_values`), pre-API OCR values preserved in `ewaybill_enrichment.ocr_field_values` (for `orgrefcode`, `destrefcode`, `PickupPoint`, `DeliveryPoint`, `Vehicle No *`, and shared LR fields — including empty OCR baselines) are restored, green borders and `api_field_values` entries are cleared on conflicting fields, agreeing shared fields retain API values and green borders, failed retries never trigger false conflicts, and manually edited fields (`ewaybill_manual_fields`, including edits made on non-green fields) are never overwritten. Evaluates `status` (`CANCEL`) and IST `validUpto` expiry to attach non-blocking warnings (`"This E-Way Bill is cancelled."` / `"This E-Way Bill has expired."`) on affected rows and Basic Details status while retaining API fields and green borders. Computes `verification` (`verified`, `mismatch_updated`, `auto_filled`, `ocr_preserved`, `verification_unavailable`) without altering existing UI styling. Single dates keep native `dd-mm-yyyy` Excel cells and single `ValueOfGoods` stays numeric; multiple E-Way Bills/dates/invoice values export as comma-separated text strings preserving exact record order and repeated values inside the 58-column 1-row-per-LR Excel format, with state-code suffix stripping (`Origen`, `Destination`, `PickupPoint`, `DeliveryPoint`) and `FTL -> F` conversion applied only at final Excel export level.
* **Backend-Driven Dynamic UI Highlighting, Canonical Aliases & Manual Persistence**: Both Web and Android use `ewaybill_enrichment.updated_fields` and per-row `ewaybill_items[].updated_fields` dynamically as the single source of truth for green borders, show E-Way Bill lookup status beside/below `E-Way Bill Date`, and render the collapsible `E-Way Bill & Invoice Details` table in Tab 4 (`Other Details`, replacing the removed duplicate Invoice Value input in Cargo Details while keeping an empty editable manual invoice row when no EWB exists) with zero add/delete buttons, `Manual > API > OCR` precedence, explicit compact claymorphism per-row `Fetch`/`Retry` (`Loading...` while in-flight), and a strict 3-try manual Retry/Fetch limit that transitions to disabled `Blocked` per E-Way Bill number without error loops. `_sync_alias_if_present`, Web `syncSharedFieldAliasesWeb`, and Android `_syncSharedFieldAliases` always update canonical keys (`orgrefcode`/`Origen`, `destrefcode`/`Destination`, `PickupPoint`, `DeliveryPoint`, `Vehicle No *`/`vehno`) and update optional legacy aliases only when already present without injecting extra keys; Excel normalizers (`map_to_gr_row`, `getBnfFieldValue`, `ExcelService`) enforce canonical-key precedence over stale legacy aliases on saved records, and `ewaybill_manual_fields` + `ewaybill_enrichment.ocr_field_values` persist across local & cloud save/reopen (`user_cloud_service.py`, `toCloudDoc`/`fromCloudDoc`, `normalizeEwbEnrichmentMetaWeb`, `BatchItem.normalizeEwbEnrichment`). Note: the 58-column LR schema carries trade-name-only `cngr *` / `cnge *` + GSTINs with no separate Consignor/Consignee Street/City/Pincode/State form fields.

---

## 9. Recent Changes (December 11, 2026 — `fix/main/fixing-bugs`)

* **Backend Session & Ownership Enforcement (`backend/main.py`, `backend/file_lifecycle_service.py`, `backend/audit_snapshot.py`)**: Replaced unauthenticated `_resolve_user_from_request` fallback with `_require_authenticated_user` across protected routes and `/uploads`, `/snapshots`, and `/export/upload_LR` file endpoints; added `user_id`-primary (with legacy `mobile` fallback and conflict rejection) ownership checks (`is_entry_owned_by`, `is_export_owned_by`, `_is_uploaded_file_owned_by_user`, `_is_excel_owned_by_user`); sanitized `req.documents` file references in `save_user_cloud_batch` (removed invalid `req.documents` calls from `clear_user_cloud_storage` and `undismiss_user_cloud_upload`).
* **Android Session, Cancel & Authenticated Image Previews**:
  * **Expired Session Guard (`lib/main.dart`, `lib/state/batch_controller.dart`, `lib/views/login_screen.dart`)**: `OcrToExcelApp` passes `loadSavedSessionOnInit: false` and `_loadSavedSession()` skips expired/token-backed preloads so `LoginScreen._checkExistingSession()` validates the 24-hour session before loading cached data or calling `hydrateFromCloud()`, calling `clearExpiredSessionMemory()` on expiry without deleting saved LR caches.
  * **Verified LR Cancel Fix (`lib/views/screens/edit_bilty_screen.dart`)**: Extracted `_applyCancelAndPop()` / `_handleCancelPressed()` so cancelling an already-verified LR restores the original verified `BatchItem` and discards unsaved edits instead of marking `is_cancelled` / `pending_verification`.
  * **Authenticated Previews (`lib/services/app_config_service.dart`, `lib/state/batch_controller.dart`, `billing_image_viewer.dart`, `image_queue_card.dart`, `edit_bilty_screen.dart`, `home_screen.dart`)**: Added `AppConfigService.setSessionToken()` / `buildAuthHeaders()` synced on login/logout and passed `Authorization: Bearer <token>` headers to `Image.network` and `NetworkImage` preview requests.

---

## 10. Recent Changes (December 24, 2026 — Isolated Multiple-LR Single-PDF Support)

* **Isolated New Modules**:
  * `backend/services/multi_lr_service.py`: Handles grouping, original PDF preservation (`_ORIGINAL.pdf` saved via `audit_snapshot.save_uploaded_lr_document` and registered with owner metadata via `file_lifecycle_service.record_file_creation`, verified with `get_metadata_by_id(batch_id)`; cleans up the new file and returns HTTP 500 `ORIGINAL_PDF_REGISTRATION_FAILED` if registration fails), PDF splitting by LR pages (`fitz`), and sequential (one-by-one) per-LR processing with independent partial-failure isolation (`failed_groups`). Keeps the existing 15-page upload limit with no extra max-LR hard cap. Reuses the untouched single-LR `POST /extract-handwriting` handler via `InternalSplitRequest` + `allow_multi_lr="false"`.
  * `backend/static/multi_lr.js`: Isolated Web LR Switcher Bar UI (`MultiLrUI` configured via closure getters/setters in `index.html`), response ingestion with duplicate LR reporting and independent `failed_groups` warnings (shown even when all extracted LRs are duplicates), pill switching that calls `syncCustomizationFormToActiveItem()` on `screen4b_customization` (aborting switch with `console.warn` if sync fails), and auto-advance to next pending LR after verify.
  * `lib/views/widgets/multi_lr_switcher_bar.dart`: Isolated Android LR Switcher Bar widget matching the Web layout, with `siblingsFor()` / `nextPendingFor()` helpers.
* **Zero Extra Gemini Calls for Single-LR PDFs**: Normal single-LR scanned PDFs still make **1** Gemini OCR call (`has_multiple_different_lrs: false` exits immediately). Only when multiple LRs are confirmed (via text-layer pre-check OR the existing 1st Gemini OCR call) does `multi_lr_service.process_multi_lr_pdf()` run; if all pages are already assigned LR numbers in `page_lr_entries`, it skips the grouping call too.
* **Minimal Integration Hooks (Backward Compatible)**:
  * `backend/main.py` (`+70/-1`): Optional `multi_lr_batch_id`, `source_filename`, `source_total_pages`, `source_file_url`, `source_saved_filename`, `group_index`, `group_count` on `ParsedDocument`; optional `allow_multi_lr` form param active **only** for single-PDF uploads (`is_single_pdf_upload`). Multi-file uploads, images, and callers without `allow_multi_lr` remain completely unchanged.
  * `backend/static/index.html` (`+35/-0` plus Bug 6/7 guards): Loads `/static/multi_lr.js` synchronously, adds `#multiLrBatchBar` / `#multiLrBatchBar_custom`, configures `MultiLrUI`, sends `allow_multi_lr=true` **only** in the single-file PDF branch, shows `MULTI_LR_FAILED` errors without hiding `failed_groups` notices, preserves explicitly cleared `custom_customer` (`_custom_customer_cleared`) and manually entered `custom_freight` zeros (`_freight_manual`), renders the bar in `navigateTo`, and checks `advanceToNextPending` **only** in `saveAndVerifyFromCustomization` (so `navigateToAddMoreList` / Continue always opens `screen7_lrlist` even when sibling LRs are pending).
  * Android (`extraction_result.dart`, `gemini_backend_service.dart`, `batch_controller.dart`, `edit_bilty_screen.dart`, `customization_driver_screen.dart`): Adds optional `multiDocuments` and `multiLrWarning`, parses `multi_lr: true` **only** in single-file `extractHandwriting` for `.pdf` (`extractMultipleFiles` untouched), parses `failed_groups`/`failed_count` and HTTP 422 `MULTI_LR_FAILED`, checks `parseResult.multiDocuments.isNotEmpty` before single-LR duplicate check/enrichment/unverified-item cleanup so duplicate first LRs do not reject remaining valid LRs in the PDF, deduplicates normalized non-empty/`!= '0'` LR numbers within the same PDF via `seenMultiLrNos` and checks `isDuplicate` against each split LR's `saved_filename` (not the shared parent PDF filename), combines duplicate and extraction-failure warnings into a single notice dialog, inserts each extracted LR once, mounts `MultiLrSwitcherBar`, and auto-advances to the next pending LR on verify.

---

## 11. Recent Changes (December 26, 2026 — `fix/main/add_department_configuration`)

* **Branch Scope**: Two commits ahead of `main` / `origin/main` (`15` files changed, `+2,137 / -390` lines):
  * `7a5d185` — `feat(department): implement customer-based department filtering across backend, web, and android`
  * `666efa3` — `fix(dissapper LR): Fix verified LRs disappearing on refresh, logout/login, and app restart`

### 11.1 Customer-Based Department Grouping & Filtering (`7a5d185`)
* **Canonical Grouping Rules** (shared across Backend, Web, and Android):
  * Any customer name starting with `GLOBAL` (case-insensitive, collapsed whitespace) normalizes to **`GLOBAL MARKETING`**.
  * Any customer name containing `PATANJALI PARIVAHAN` normalizes to **`PATANJALI PARIVAHAN PRIVATE LIMITED`**.
  * All other customers retain their exact trimmed name; exact department strings (spelling, casing, spacing, punctuation) are preserved.
* **Backend (`backend/main.py`)**: Added `normalize_manifest_customer_name()`, `_resolve_manifest_customer_key()` (exact normalized match + unique substring fallback), and `get_departments_for_customer()`; updated `_load_manifest_data()` to store canonical keys, `validate_department_exact()` to enforce customer-scoped membership when resolved, `_validate_export_docs()` to return explicit per-customer error details, and `auto_detect_department()` to scope candidates to the resolved canonical customer.
* **Web (`backend/static/index.html`)**: Added `normalizeManifestCustomerNameWeb()`, `normalizeManifestMappingWeb()`, `resolveManifestCustomerKeyWeb()`, and `isDepartmentValidForCustomerWeb()`. `getDepartmentsForCustomerWeb()` and `getDepartmentDropdownOptionsWeb()` return only the selected customer's mapped departments (empty when customer is empty/unmapped; dropdown hints update to `"Select a Customer first"` / `"No matching departments for selected customer"`). `onCustomerSelectedWeb()` clears incompatible cross-customer departments (and `activeItem.data['Depatment Name']` / `department`), and `saveAndVerifyFromCustomization()` enforces `isDepartmentValidForCustomerWeb()`.
* **Android (`lib/services/master_data_service.dart`, `lib/views/screens/customization_driver_screen.dart`, `lib/views/screens/edit_bilty_screen.dart`)**: Added `normalizeManifestCustomer()`, `normalizeManifestMap()`, and `resolveManifestCustomerKey()`; consolidated the built-in fallback map (`PATANJALI-INDORE`/`BHOPAL`/`JALNA`, `GLOBAL MARKETING REYN-DELHI`, `GLOBAL REYN-MH`, etc.) and normalized cached/API-loaded manifest maps. `getDepartmentsForCustomer()` / `getDepartmentDropdownOptions()` return only departments mapped to the selected customer. Changing `Customer` in `EditBiltyScreen` or `_onCustomerChanged()` in `CustomizationDriverScreen` clears incompatible departments (resetting `_invalidDepartment`), while `_custom_edited == 'true'` keeps unrecognized free-text entries visible so validation catches them.

### 11.2 Verified LR Persistence Fix (`666efa3`)
* **Backend (`backend/main.py`, `backend/user_cloud_service.py`)**:
  * Added `_get_verified_cloud_data_for_actor()` and `reconcile_user_id_for_mobile()`: reconciles a stale `user_id` inside `cloud_db/<mobile>.json` **only** when the file matches the exact authenticated mobile, `actor_user_id` matches the authoritative `users.json` record, and the stale `user_id` does not belong to any other user; otherwise fails closed (`403`).
  * Applied `_get_verified_cloud_data_for_actor()` across `_is_uploaded_file_owned_by_user`, `_is_excel_owned_by_user`, `get_export_audit_history`, `get_previous_uploads`, `get_user_cloud_storage`, and `save_user_cloud_batch`.
  * Updated `save_user_active_batch(..., allow_empty_overwrite=False)` to merge previously persisted verified LRs that were not explicitly removed via `dismissed_uploads`, preventing empty/unhydrated client pushes from wiping verified records. Both `save_user_active_batch` and `record_uploaded_lr` also refresh stored `user_id` / `user_name`.
* **Web (`backend/static/index.html`)**:
  * Added user-scoped `localStorage` verified backup (`bnf_verified_batch_backup_<id>`) storing only verified, non-cancelled items with heavy media stripped (`_stripHeavyMediaForBackupWeb()`), preserved on logout alongside `bnf_completed_lr_ids_*`.
  * Added `hasHydratedCloudBatchForUser` and `_hasPendingCloudBatchSync` guards preventing unhydrated empty overwrites; updated `syncUserBatchToCloud()` with `{ immediate, keepalive, userSnapshot, docsSnapshot }`, added `pagehide`/`beforeunload` flush hooks, switched verify and delete paths to `{ immediate: true }`, and made `logoutUser()` flush pending verified LRs (3s timeout) before revoking the session token.
  * `loadUserBatches()` immediately restores local verified backup, merges cloud + local verified items on hydration, and pushes local-only verified LRs back to cloud. `applySuccessfulLogin()` clears in-memory state on user switch; explicit **Clear All** cancels pending debounced syncs and uses `saveUserBatches({ skipCloudSync: true })`.
* **Android (`lib/services/user_cloud_service.dart`, `lib/state/batch_controller.dart`, `lib/views/home_screen.dart`, `lib/views/login_screen.dart`)**:
  * Added `_resolveSessionToken()` across all `UserCloudService` calls (`explicitToken` -> `AppConfigService.instance.sessionToken` -> `SharedPreferences`).
  * Added `_hasHydratedCloudBatchForUser`, `flushCloudSync()`, and `triggerCloudSync({ bool immediate })` (immediate sync when `normalized.isVerified` or when local-only verified LRs are missing from cloud).
  * `home_screen.dart` logout flushes pending cloud sync (3s timeout) before clearing state / revoking token; `clearUserCachesOnLogout()` retains verified, non-deleted items inside `bnf_active_batch_<userKey>` and preserves `bnf_completed_items_<userKey>`.
  * `login_screen.dart` persists `bnf_user_token` / `bnf_user_mobile` / `bnf_user_name` to `SharedPreferences` *before* calling `setActiveUser()` (fixing a post-login hydration token race).
  * `deleteLr` calls now pass `sessionToken: _activeSessionToken`.

### 11.3 Modified Files & Test Coverage (Not Executed)
* **Backend**: `backend/main.py`, `backend/user_cloud_service.py`
* **Web**: `backend/static/index.html`
* **Android**: `lib/services/master_data_service.dart`, `lib/services/user_cloud_service.dart`, `lib/state/batch_controller.dart`, `lib/views/home_screen.dart`, `lib/views/login_screen.dart`, `lib/views/screens/customization_driver_screen.dart`, `lib/views/screens/edit_bilty_screen.dart`
* **Tests Added / Updated (**Not Executed** — status unverified)**:
  * `backend/test_customer_department_filtering.py` (new)
  * `backend/test_verified_lr_persistence.py` (new)
  * `test/customer_department_filtering_test.dart` (new)
  * `test/patanjali_search_date_parity_test.dart` (updated)
  * `test/verified_lr_persistence_test.dart` (new)

### 11.4 Known Edge Cases & Risks
1. **Over-broad `GLOBAL*` Prefix Rule**: `startswith("GLOBAL")` / `startsWith('GLOBAL')` folds any unrelated future customer starting with `"GLOBAL"` (e.g., `"Global Logistics"`, `"Global Pharma"`) into **`GLOBAL MARKETING`**.
2. **Unmapped Customer Fallback to All Departments**: In `auto_detect_department` (Backend), `autoDetectDepartment` (Android), `autoDetectDepartmentWeb` (Web), and corresponding validators (`validate_department_exact`, `isDepartmentValid`, `isDepartmentValidForCustomerWeb`), a non-empty customer absent from `ManiFest.xlsx` falls back to **all** customers' departments.
3. **Web `onCustomerSelectedWeb()` Fallback**: `const custVal = (custInput?.value.trim()) || (editCustInput?.value.trim())` falls back to `edit_customer` when `custom_customer` is explicitly cleared on Screen 4b.
4. **Web `_postCloudBatchSyncWeb()` Retry Gap**: `_hasPendingCloudBatchSync = false` is cleared *before* `fetch` resolves; on network failure, `5xx`, or `401`, the flag remains `false` so `pagehide`/`beforeunload` will not retry, and raw `fetch` (used for `keepalive`) bypasses `authFetch` auth handling.
5. **Delete vs. Merge Identifier Mismatch**: `delete_user_lr_record()` matches `id`, `saved_filename`, `filename`, `file_name`, `file_id`, `upload_id`, **and** `data.grno` / `LR No *` / `BNF LR No`, whereas `_doc_matches_any_key()` in `save_user_active_batch()` checks only the 6 top-level fields. An LR deleted solely by LR number can be re-merged by a stale push.
6. **Silent Fail-Closed Exceptions**: `_get_verified_cloud_data_for_actor()` catches `Exception` and returns `None` (`403`) without logging, making rare reconciliation failures harder to diagnose.
7. **On-Disk Post-Logout Verified Cache**: Web (`bnf_verified_batch_backup_<id>`) and Android (`bnf_active_batch_<userKey>`) retain verified LR data on disk after logout (isolated by user key so other accounts cannot view it in the UI, but still stored locally on shared devices).
8. **Web `Clear All` Offline Race**: `Clear All` calls `saveUserBatches({ skipCloudSync: true })` (clearing local backup immediately); if the separate `/api/user-cloud-storage/clear-all` call fails offline, cloud items reappear on the next refresh.

---

## 12. Recent Changes (December 30–31, 2026 — `feat/main/frontend-versioning-packing-box`)

* **Automatic Web Frontend Versioning, `no-cache` Revalidation & Auto-Update (`backend/main.py`, `backend/static/index.html`)**:
  * Added `_get_file_short_hash()`, `_get_web_version_info()` (12-char SHA-256 cached by `(mtime_ns, size)` across `index.html` and `.js`/`.css` assets under `backend/static/`), and `_inject_web_versioning()`. Zero manual version bumping is required — modifying any frontend file automatically updates both the asset hash and `app_version`.
  * `GET /`, `GET /web`, and `GET /static/index.html` rewrite local `/static/*` URLs (e.g., `/static/multi_lr.js?v=<hash>`), inject `<meta name="app-version">` and `window.__APP_VERSION__`, and serve with `Cache-Control: no-cache`, `ETag` (`304 Not Modified` when unchanged), and `X-App-Version`.
  * Replaced the plain `StaticFiles` mount for `/static` with `GET /static/{file_path:path}` enforcing `realpath` traversal protection, `ETag` / `304 Not Modified`, `X-App-Version`, and `Cache-Control: no-cache` so browsers always revalidate with the server and reuse the cached file when unchanged.
  * Added `add_app_version_header` HTTP middleware attaching `X-App-Version` (and exposing it in `Access-Control-Expose-Headers`) on every backend response so open tabs detect deploys passively on any API call.
  * Added HTML `<meta http-equiv="Cache-Control" content="no-cache" />` in `backend/static/index.html`, `GET /api/version` (`no-store`), and `"app_version"` in `GET /api/health`.
  * Added a subtle bottom-right version badge (`#appVersionBadge`) and a top-center update banner (`#appUpdateBanner`). Client checks run via wrapped `window.fetch` (`X-App-Version` header inspection), on initial load, `pageshow` (`event.persisted` / bfcache), `visibilitychange`, `focus`, and every 60 seconds (5s throttle). When a newer version is detected, it **auto-reloads once** (`sessionStorage` guard `bnf_reloaded_for_version`) when idle and not on `screen3_ocr`/`screen4_edit`/`screen4b_customization`; otherwise it displays the **Reload / Later** banner so unsaved edits are preserved.
  * Deployed to `192.168.1.7` (commit `67a79db`, live version `9fa167e22ec5`, FastAPI `:9015` behind `nginx/1.24.0`).
* **Permanent `"Box"` in `Packing` Column (`backend/main.py`, `backend/static/index.html`)**:
  * Added `PERMANENT_PACKING_VALUE = "Box"` in `backend/main.py` and forced `packing` / `Packing` (Column `R`, index `17`) to `"Box"` in `canonicalize_extracted_data()` and `map_to_gr_row()` (overriding OCR/saved values such as `"CTR"`, `"Cartons"`, `"BAG"`, or blank while leaving numeric `PCS` / Column `AK` untouched).
  * Updated `#edit_packing` (`value="Box" readonly`), `getBnfFieldValue('Packing')`, `populateEditForm()`, and `syncEditFormToActiveItem()` in `backend/static/index.html` to always show and store `"Box"`.
  * Android (`lib/`) and `deploy` were intentionally left unchanged.
* **Backend Test Suite Maintenance & Verification (`16/16` Passing)**:
  * Added `backend/test_versioning_and_packing.py` (6/6 passing) covering HTML rewriting, `/static/index.html`, `/api/version` & `/api/health`, `X-App-Version` middleware & CORS exposure, `/static/*` `no-cache`/`ETag`/`304`/traversal behavior, automatic hash updates, permanent `"Box"` mapping & `.xlsx` export, and Web inline script checks.
  * Updated 4 outdated backend test files to match current backend contracts: `backend/test_15_page_validation.py` (authenticated `test_session` header), `backend/test_five_changes_backend.py` (`origin_city` params for `auto_detect_department`), `backend/test_plan_implementation.py` (58-column headers, `dd-mm-yyyy` dates, blank `PMark`, `"Box"` `Packing`, mandatory `Freight`), and `backend/test_web_fixes.py` (HTTP `502` and friendly invalid-JSON detail).
  * Executed `venv/bin/python run_tests.py --python-only`: **PASS (`16/16` files passed)**.
  * Note: Flutter tests were also executed via `/home/deepak/develop-flutter/flutter/bin/flutter test` (`229 passed, 34 failed`, pre-existing — no Android files were modified on this branch).

