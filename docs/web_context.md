# OCR to Excel: Web Component Context & Architecture Guide
> **Updated: December 4, 2026** — Reflects the **58-column [`Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx`](Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx)** schema (`PickupPoint`, `DeliveryPoint`, `EwayBillDate`, plus `BA–BF`: `ExpectedDeliveryDate`, `Reference`, `ShipmentNo`, `OrderNo`, `OrderDate`, `LoadingTime`), **24-hour (`HH:MM`) Combined Text Input + Compact Anchored Clock Picker** (`#loading_time_picker_popup`: `00–23` Hour, `00–59` Minute, live `HH:MM` preview, `Cancel`/`Save`, `window.visualViewport` bounds, zero `AM/PM`, native SheetJS `z: 'hh:mm'`), 3-step global flow bar, inline live searchable dropdowns (`bindSearchableDropdownWeb()`), Save & Verify input preservation across validation failures and Back/tab navigation (`syncCustomizationFormToActiveItem()`, `skipPopulate: true`), mandatory `ShipmentNo` (Tab 2) / `Goods` (Tab 3) / `LoadingStartDate` (Tab 3) / `LoadingTime` (Tab 3), optional `ConsigneeGST` / `OrderNo` / `OrderDate`, auto-computed `ExpectedDeliveryDate` & `TransitDays` with manual override flags, strict calendar-validated `E-Way Bill Valid Upto` decoupled from Driver `Valid Up to *`, disabled `driver_master.json` auto-fill, Web-only Unicharm default `Customer = "Global Marketing"` (`client_source="web"`), and Web-specific Excel export rules (`Branch` lookup from `BookingCounterMast.xlsx`, blank `CustomerRefcode`/`staxpaidby`/`DeliveryType`).

---

## 1. Executive Summary & Overview

The **Web Component** of the **OCR to Excel** system is a browser-based single-page application (SPA) designed for **Box N Freight (BNF)** logistics operations. It processes scanned, photographed, and PDF consignment notes (bilty documents), extracts logistics data into the standardized **58-column Excel format ([`docs/Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx`](Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx))**, maintains a per-user audit lifecycle trail with export history, and supports soft deletion with a recycle bin.

The Web Studio is served directly by the FastAPI backend (`backend/main.py`) from [`backend/static/index.html`](../backend/static/index.html) at `http://localhost:8000/` (and `/web`) or over local LAN IP addresses.

---

## 2. Web Technology Stack & Dependencies

| Layer | Technologies & Libraries | Key Responsibilities |
| :--- | :--- | :--- |
| **Markup & Styling** | **HTML5**, **Tailwind CSS (CDN)**, Custom CSS | Responsive logistics portal layout for desktop, tablet, and mobile browsers. |
| **Icons** | **Lucide Icons (`lucide.dev`)** | UI iconography across upload, verification, preview, clock/calendar pickers, and audit tables. |
| **Excel Processing** | **Backend `openpyxl` (`/api/export-excel-meta`) + SheetJS (`xlsx-0.20.1`)** | Primary **58-column** `.xlsx` generation via FastAPI backend; SheetJS client-side fallback (`generateClientExcelWorkbook()`) with native date (`z: 'dd-mm-yyyy'`) and time (`z: 'hh:mm'`) formatting. |
| **Offline OCR Fallback** | **Tesseract.js (CDN)** | Browser-side ML OCR fallback (`extractViaClientMlOcr()` / `parseClientBnfText()`) when backend is unreachable. |
| **Networking** | **Fetch API**, `FormData`, `AbortController` | Multipart uploads (`/extract-handwriting` with `client_source='web'`), JSON exports (`/api/export-excel-meta`), and blob/link downloads. |
| **Storage** | Browser `localStorage` + IndexedDB (`ImageDB`) | Session user metadata, cached batches, tombstones, and high-res document previews. |
| **Backend Integration** | **FastAPI** (`backend/main.py`), Python | Gemini Vision OCR (`gemini-3.5-flash-lite` default, single-call `120 DPI`), master `.xlsx` loaders, `.xlsx` generation, and 30-day audit purge. |

---

## 3. End-to-End Web Workflow & Screens

The Web Studio organizes operations across `.screen-view` views and modals, coordinated by a sticky **3-Step Global Flow Bar** (`#globalFlowFooter`: `flow_1` *Upload LR* → `flow_2` *LR & Master Verification* → `flow_3` *LR List*):

### Screen 1: Login & OTP Gate (`#screen1_login`)
* **Mobile & User Name**: 10-digit mobile number (`+91`) and user name.
* **Auth Endpoints**: Supports direct login (`POST /api/auth/login`) and OTP flow (`POST /api/auth/send-otp`, `POST /api/auth/verify-otp`) with session state and `Authorization: Bearer <token>`.
* **Security Gate**: Navigating to protected screens without `currentUser` redirects to `#screen1_login`.

### Screen 2: Intake & Multi-File Upload Hub (`#screen2_upload`)
* **Upload Sources**: Drag & drop, multi-file picker (images & PDFs), clipboard paste (`Ctrl+V`), webcam capture, and multi-file PDF assembly (`POST /api/assemble-pdf`).
* **Previous Uploaded LRs**: Displays user-isolated upload history synced via `/api/previous-uploads` and `/api/user-cloud-storage`, with delete/clear actions and re-open for editing.
* **OCR Engine Selection**: Primary **Gemini Vision** (`POST /extract-handwriting` sending `client_source='web'`) with automatic non-blocking **Tesseract.js** fallback modal (`#serverFallbackModal`) if the backend is unreachable.

### Screen 3: OCR Processing (`#screen3_ocr`)
* Displays live progress and a 5-step checklist (`Image(s) Uploaded` → `Reading LR Document` → `Extracting Consignment Details` → `Mapping with BNF 58-Column Format` → `Data Validated`).
* Rejects non-LR / invalid documents (`INVALID_LR`), multi-LR packets (`MULTIPLE_LRS`), >15-page packets (`PAGE_LIMIT_EXCEEDED`), and duplicate LR numbers.

### Screen 4: Split-Screen 4-Tab Consignment Editor (`#screen4_edit`) & Master Verification (`#screen4b_customization`)
* **Screen 4 (`#screen4_edit`)**: Left pane shows zoomable/rotatable/paginated LR document preview; right pane provides **4 categorized tabs**:
  * **Tab 1 — Basic Details (`basic`)**: LR No * (`edit_grno`), LR Date * (`edit_grdt`), E-Way Bill Date (`edit_ewaybilldt`, defaults to LR Date), Customer Name * (`edit_customer` inline live searchable dropdown — defaults to `"Global Marketing"` on Unicharm LRs), Origin (`edit_org`), Destination (`edit_dest`), Pickup Point (`edit_pickup_point`), Delivery Point (`edit_delivery_point`), Vehicle No * (`edit_vehno`), Vehicle Type * (`edit_vehtype` inline live searchable dropdown).
  * **Tab 2 — Consignor / Consignee (`parties`)**: Consignor * (`edit_cngr` — preserved intact, e.g., `"UNICHARM INDIA PVT. LTD., ..."`), Consignor GSTIN * (`edit_cngrgst`), Consignee * (`edit_cnge`), Consignee GSTIN (`edit_cngegst` — **optional**; 15-character format-validated only if non-empty), Reference (`edit_reference`, optional), and **Shipment No *** (`edit_shipment_no` — **mandatory**).
  * **Tab 3 — Cargo Details (`goods`)**: Description of Goods * (`edit_goods` — **mandatory** inline live searchable dropdown validated/filtered against `GoodsMaster.xlsx`, with `_goods_manual` flag preserving manual entries), Packages (`edit_pkgs`), Packing (`edit_packing`), Actual Weight (`edit_aweight`), Charged Weight (`edit_cweight`), Private Mark (`edit_pmark`, leave blank), Declared Value (`edit_valgoods`), same-row **Loading Date *** (`edit_loading_date`, `DD-MM-YYYY` + hybrid calendar picker) & **Loading Time *** (`edit_loading_time`, `HH:MM` combined manual text input + `#edit_loading_time_picker_btn` clock icon button + inline `#edit_loading_time_error`), and same-row optional **Order No** (`edit_order_no`) & **Order Date** (`edit_order_date`, `DD-MM-YYYY`).
  * **Tab 4 — Other Details (`other`)**: Product Code (`edit_productcode`), E-Way Bill No (`edit_eway`), E-Way Bill Valid Upto (`edit_validupto` — strictly calendar-validated via `sanitizeEwbValidUptoWeb()`; empty if missing/invalid, decoupled from Driver DL `Valid Up to *`), Invoice No (`edit_invno`), Invoice Date (`edit_invdt`), Freight Term (`edit_grtype`), Other Charges (`edit_oamount`), Expected Delivery Date (`edit_expected_delivery_date`), and Transit Days (`edit_transit_days`, auto-computed from `GrDate`/`ValidUpto` with `manualOverride` tracking via `recomputeAutoFieldsOnEditFormWeb()`).
* **Compact Floating 24-Hour Loading Time Picker (`#loading_time_picker_popup`)**:
  * Anchored compactly near `#edit_loading_time` (never covers the full screen; positioned within browser `window.visualViewport` bounds by `positionLoadingTimePickerPopupWeb()`).
  * Contains `Hour (00–23)` (`#ltp_hour`), `Minute (00–59)` (`#ltp_minute`), live `Selected Time` preview in `HH:MM` (`#ltp_preview`, initial `--:--`), `Cancel` (`#ltp_cancel_btn`), and `Save` (`#ltp_save_btn`, disabled until both Hour and Minute are selected). No `AM`/`PM` selector exists or is accepted.
  * Reopening initializes dropdowns from the current valid `HH:MM` value; `Save` writes `HH:MM`, clears errors, updates item state, and closes; `Cancel` closes without overwriting prior text.
  * Direct manual entry validates `00–23` hours and `00–59` minutes, blocks incomplete/invalid/`AM`/`PM` strings on blur & `Save & Verify`, and displays clear error text without clearing user input.
* **Screen 4b (`#screen4b_customization`)**: Master Data & Driver verification:
  * **Customer & Department**: Inline live searchable dropdowns (`custom_customer`, `custom_dept`) autocompleted/validated case-insensitively for Customer and strictly for Department against [`docs/ManiFest.xlsx`](ManiFest.xlsx) (so `"Global Marketing"` resolves `"GLOBAL MARKETING"` departments cleanly).
  * **Counter * (`#custom_counter`)**: Inline live searchable dropdown populated and validated strictly against Column 1 (`Counter Name`) of [`docs/BookingCounterMast.xlsx`](BookingCounterMast.xlsx) via `/api/master/counters`.
  * **Freight Charge ***: Mandatory manual numeric input (`custom_freight`).
  * **Product Type * (`#custom_product_type`)**: Inline live searchable dropdown with `Surface-FTL` (default), `Surface-PTL`, `Global-TT`, `Global-MT`, `AIR` (kept separate from `productcode`).
  * **Driver Fields**: `autoFetchAndFillMasterDriverWeb()` is **disabled** (`driver_master.json` auto-fill is turned off) — driver fields remain empty unless extracted directly from the uploaded LR/DL packet or entered manually. Driver DL `Valid Up to *` (`custom_license_valid`) is strictly separated from E-Way Bill `Valid Upto` (`edit_validupto`).
  * **Save & Verify Preservation & Selective Highlights**: Failing Save & Verify syncs Step 2 and Screen 4b inputs first (`syncCustomizationFormToActiveItem()` / `syncEditFormToActiveItem()`), preserves all entered values across modal close, Back (`handleCustomizationBackToScanData()` / `handleEditBack()`), and tab jumps (`navigateTo('screen4_edit', { skipPopulate: true })`), and highlights only empty/invalid fields (`STEP2_INPUT_CONFIG`, `CUSTOMIZATION_INPUT_CONFIG`, `BNF_MANDATORY_FIELDS`).

### Screen 5: Verified LR Summary (`#screen5_verified`)
* Confirmation badge and summary card (`v_grno`, `v_veh`, `v_cust`, `v_dept`, `v_counter` showing the Counter name, `v_driver`, `v_mobile`, `v_vehcat`, `v_from`, `v_to`, `v_pkgs`, `v_wt`, `v_val`, `v_created_at`).
* Actions: `Edit Again`, confirm to Batch Queue, or open Excel Preview.

### Screen 7: Batch Queue (`#screen7_lrlist`) & Lifecycle Modal (`#historyModal`)
* Search/filter active batch items, inspect/edit, soft-delete to Recycle Bin (`/api/user-cloud-storage/delete-lr`), or trigger `Generate Excel`.
* **`#historyModal`**: Displays field-level Version History & Diffs (with restore via `POST /api/files/restore-version`), Deleted Items / Recycle Bin (restore via `POST /api/files/restore-deleted`), and 30-day retention cleanup.

### Screen 8: Excel Preview & Export History (`#screen8_excel_preview`) + Spreadsheet Modal (`#excelPreviewModal`)
* **Tab 1 — Sheet 1: BNF Import Format (58 Columns) (`#s8TabBtn_sheet1`)**: Summary table (`#bnfPreviewTable`), full 58-column interactive spreadsheet preview modal (`#excelPreviewModal`, rendered using `BNF_49_COLUMNS` / `BNF_58_COLUMNS` and `getBnfFieldValue()` including `LoadingTime` in Column `BF`), bottom-left **Add More LR**, and bottom-right **Generate Excel**.
* **Tab 2 — Sheet 2: Audit Snapshot & Lifecycle Log (`#s8TabBtn_audit`)**:
  * **Export History (`#exportHistoryTbody`)**: User-isolated list of exports from `/api/export-audit/history` with direct download links (`/api/download-export/{filename}`).
  * **Download All My Exported LRs (.xlsx)**: Calls `downloadAllMyExportedLrs()` → `GET /api/export-audit/download-all?mobile=...&client_source=web`.

### Screen 9: Excel Generated (`#screen9_excel_generated`)
* Displays export confirmation, file size, LR count, file name, audit metadata, direct download trigger, and **Start New Batch**.

---

## 4. Standard 58-Column Schema (`Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx`) & Web-Only Rules

The Web Studio previews and exports **58 columns** matching [`docs/Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx`](Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx) (`BNF_49_COLUMNS` / `BNF_52_COLUMNS` / `BNF_58_COLUMNS` in `index.html`, `LR_FORMAT_58_HEADERS` / `LR_FORMAT_49_HEADERS` in `backend/main.py`) with zero asterisks:

```text
 1. Branch             16. ConsigneeGST       31. SGST               46. EwayBillNo
 2. GrNo               17. ProductName        32. IGST               47. EwayBillDate
 3. GrDate             18. Packing            33. Received           48. ValidUpto
 4. GrType             19. PMark              34. Advance            49. InvoiceNo
 5. Customer           20. Goods              35. CollectionBranch   50. InvoieDate
 6. CustomerDepartment 21. VehicleNo          36. FTL                51. ValueOfGoods
 7. Countername        22. VehicleTypeName    37. PCS                52. viaborder
 8. TransitDays        23. DriverName         38. OrderWeight        53. ExpectedDeliveryDate
 9. Origen             24. DriverMobileNo     39. ActualWeight       54. Reference
10. Destination        25. DrivingLicenseNo   40. ChargableWeight    55. ShipmentNo
11. PickupPoint        26. DrivingValidUpto   41. ContractWeight     56. OrderNo
12. DeliveryPoint      27. LoadingStartDate   42. ExtraMt            57. OrderDate
13. Consignor          28. Freight            43. CustomerRefcode    58. LoadingTime
14. ConsignorGST       29. OtherAmount        44. staxpaidby
15. Consignee          30. CGST               45. DeliveryType
```

### Web-Specific Field Rules (`client_source="web"` / `web_mode=True`)
1. **Unicharm Customer Default (`"Global Marketing"`)**:
   - When a Unicharm LR (`Unicharm`, `Vuicharm`, `Uvicharm`, `Micharm` in prompt type, customer, consignor, consignee, or client OCR text) is uploaded or exported from Web, `Customer Name *` / `Customer` (Col 5) defaults to **`"Global Marketing"`** instead of `"UNICHARM INDIA PVT. LTD."`.
   - `Consignor` (`cngr *`, Col 13) and `ConsignorGST` (Col 14) remain preserved from the document, and explicit non-Unicharm manual edits (e.g., `"GLOBAL MARKETING REYN"`) are never overwritten.
   - Non-web / Android requests (`client_source` omitted / `web_mode=False`) continue using `"UNICHARM INDIA PVT. LTD."`.
2. **`Branch` vs `Countername` (Counter preserved intact)**:
   - `Countername` (Col 7) always keeps the exact Counter Name from `BookingCounterMast.xlsx` (e.g., `KOL`, `BANG-01`, `1`, `BHIWANDI-01`).
   - `Branch` (Col 1) is resolved from [`docs/BookingCounterMast.xlsx`](BookingCounterMast.xlsx) (`Branch Name` column) via `getBranchNameForCounterWeb(counterName)` on the frontend and `get_branch_name_for_counter(counter_name)` on the backend (e.g., `KOL` → `KOLKATA`, `BANG-01` → `BANGLORE`, `1` → `NAGPUR_1`, `BHIWANDI-01` → `BHIWANDI_1`), or left empty `""` if no Counter is matched.
3. **Always Empty Web Fields (`CustomerRefcode`, `staxpaidby`, `DeliveryType`)**:
   - Columns 43–45 (`CustomerRefcode`, `staxpaidby`, `DeliveryType`) are always forced empty (`""` in Web UI/SheetJS and `None` / blank cell in backend `.xlsx` exports when `client_source == "web"`), overriding legacy `'CM001'`, `'C'`/`'E'`, and `'G'`/`'D'` defaults.
   - Non-web / Android requests (`web_mode=False`) continue using their existing defaults unchanged.
4. **Extended GTInfiniti Columns (`BA–BF` & Auto-Calculations)**:
   - `PickupPoint` (Col 11) defaults from `Origen`; `DeliveryPoint` (Col 12) defaults from `Destination`; `EwayBillDate` (Col 47) defaults from `GrDate`; `LoadingStartDate` (Col 27) defaults from `GrDate`; `ExpectedDeliveryDate` (Col 53 / `BA`) computes from dispatch date + `TransitDays`; `Reference` (Col 54 / `BB`), `OrderNo` (Col 56 / `BD`), and `OrderDate` (Col 57 / `BE`) are optional; `ShipmentNo` (Col 55 / `BC`) and `LoadingTime` (Col 58 / `BF`) are mandatory.
5. **Mandatory Rules, Consignee GSTIN & E-Way Bill `ValidUpto` Separation**:
   - **Mandatory (`BNF_MANDATORY_FIELDS` — 17 keys)**: `GrNo`, `GrDate`, `Customer`, `Consignor`, `ConsignorGST`, `Consignee`, `Goods`, `VehicleNo`, `VehicleTypeName`, `ShipmentNo`, `DriverName`, `DriverMobileNo`, `DrivingLicenseNo`, `DrivingValidUpto`, `LoadingStartDate`, `LoadingTime`, `Freight`.
   - **Consignee GSTIN (`ConsigneeGST` / `edit_cngegst`)**: Optional; never blocks empty Save & Verify or backend export (`_validate_export_docs`), while preserving non-empty values and validating 15-character GSTIN format when provided.
   - **E-Way Bill `ValidUpto` (`edit_validupto`)**: Filtered strictly through `sanitizeEwbValidUptoWeb()` and backend `_sanitize_ewb_valid_upto()` (leaving missing/invalid/placeholder values empty without affecting other date fields) and isolated from Driver `Valid Up to *` / `DrivingValidUpto`.
6. **Strict 24-Hour `LoadingTime` (`HH:MM`) & Excel Native Time Formatting**:
   - Manual entry and picker confirmation enforce `00–23` hours and `00–59` minutes (`parseStrictTime24hWeb` / `formatTime24hWeb`), rejecting `AM`/`PM` and incomplete inputs without clearing entered data.
   - Exported to Column `BF` (`LoadingTime`) as a native Excel time cell formatted with `hh:mm` in both backend `openpyxl` (`_parse_to_time_obj` / `number_format = 'hh:mm'`) and offline SheetJS (`z: 'hh:mm'`).

---

## 5. Web Backend API Endpoints & Contract

| Endpoint | Method | Payload / Params | Description |
| :--- | :--- | :--- | :--- |
| `/` & `/web` | `GET` | None | Serves `backend/static/index.html`. |
| `/download-template` & `/api/template/download` | `GET` | None | Streams `docs/Customer_Master_GTInfiniti-Consignment_Entry__5_.xlsx` (58-column BNF template). |
| `/api/auth/login`, `/send-otp`, `/verify-otp`, `/me`, `/logout` | `POST`/`GET` | Mobile/Name/OTP / Token | User authentication and token session lifecycle. |
| `/extract-handwriting` | `POST` | `multipart/form-data`: `file`/`files`, `client_source='web'`, user fields | Gemini Vision OCR (`120 DPI`), LR authenticity check, Unicharm→`"Global Marketing"`, field mapping, and automatic Easy Way Bill enrichment (`ewaybill_enrichment`). |
| `/api/ewaybill/lookup` | `POST` | Auth header/cookie + `{"ewaybill_no", "current_data", "manual_fields", "client_source": "web"}` | Controlled manual refresh lookup for Easy Way Bill details without extra Gemini calls. |
| `/api/assemble-pdf` | `POST` | `multipart/form-data` images/PDFs | Combines multi-page uploads into a single PDF dossier. |
| `/api/master/manifest`, `/parties`, `/counters`, `/vehicle-types`, `/goods-master`, `/goods` | `GET` | None | Loads runtime `.xlsx` master lists from `docs/`. |
| `/api/export-excel-meta` | `POST` | `{"documents", "format_type": "gr_bnf_49", "client_source": "web", ...}` | Builds 58-col Sheet1 (`hh:mm` time + `dd-mm-yyyy` dates) + Audit copy (`web_mode=True`), returns `download_url`. |
| `/generate-excel` | `POST` | `ExcelExportRequest` (`client_source="web"`) | Streams generated 58-col `.xlsx` workbook directly. |
| `/api/download-export/{filename}` & `/api/download-audit-export/{filename}` | `GET` | Path: `filename` | Downloads user or audit `.xlsx` export. |
| `/api/export-audit/history`, `/download-all`, `/cleanup-expired` | `GET`/`POST` | `mobile`, `client_source=web` | User-isolated export history, consolidated 58-col export, and 30-day purge. |
| `/api/previous-uploads` & `/api/user-cloud-storage/*` & `/api/files/*` | `GET`/`POST` | User mobile / token / `file_id` | Recent uploads, cloud batch sync, Recycle Bin, and version restore. |

---

## 6. Key JavaScript Functions ([`backend/static/index.html`](../backend/static/index.html))

*(Deduplicated top-level helper definitions — legacy duplicate helper blocks were removed so runtime behavior matches unit-tested helper slices cleanly.)*

* **`parseTimeHmWeb(val)` / `parseStrictTime24hWeb(val)` / `formatTime24hWeb(val)` / `formatTimeHhMmWeb(val)`**: Strict 24-hour (`00–23`, `00–59`) `HH:MM` parsers and formatters rejecting any `AM`/`PM` or letters.
* **`initLoadingTimePickerPopupWeb()` / `openLoadingTimePickerPopupWeb()` / `closeLoadingTimePickerPopupWeb()` / `toggleLoadingTimePickerPopupWeb(ev)` / `confirmLoadingTimePickerPopupWeb()` / `positionLoadingTimePickerPopupWeb()` / `syncLoadingTimePickerStateWeb()` / `updateLoadingTimeErrorUiWeb(el, isInvalid)`**: Manage the compact `#loading_time_picker_popup` (`00–23` Hour, `00–59` Minute, live `--:--` / `HH:MM` preview, `Cancel`/`Save`), clamp popup geometry inside `window.visualViewport`, preserve prior text on Cancel, initialize dropdowns from current time on reopen, and surface non-clearing validation errors.
* **`recomputeAutoFieldsOnEditFormWeb(source)`**: Auto-derives `LoadingStartDate`, `TransitDays`, and `ExpectedDeliveryDate` while respecting `dataset.manualOverride === 'true'`.
* **`normalizeUnicharmCustomerWeb(data, rawText)`**: Detects Unicharm LRs (`UNICHARM_WEB_REGEX`) across customer/consignor/consignee or raw OCR text and sets `Customer Name *`/`Customer` to `'Global Marketing'` (preserving `cngr *` and non-Unicharm manual overrides). Invoked in `enrichExtractedResultWeb()`, `parseClientBnfText()`, and `executeGenerateExcel()`.
* **`getBranchNameForCounterWeb(counterName)`**: Resolves `Branch Name` from `masterBookingCounterRecords` (`docs/BookingCounterMast.xlsx`) for a given Counter.
* **`getBnfFieldValue(data, fieldKey)`**: Maps item data into `BNF_49_COLUMNS` (`BNF_58_COLUMNS`), prioritizing canonical keys (`orgrefcode` over `Origen`, `destrefcode` over `Destination`, `PickupPoint`, `DeliveryPoint`, `Vehicle No *`), resolving `Branch` from the Counter, preserving `Countername`, defaulting `PickupPoint`/`DeliveryPoint`/`EwayBillDate`, stripping trailing state-code suffixes on the four Excel location columns and converting `FTL -> F` strictly at Excel output level, returning formatted `LoadingTime` (`HH:MM`), and returning `''` for `CustomerRefcode`, `staxpaidby`, and `DeliveryType`.
* **`enrichExtractedResultWeb(result)`**: Post-processes `/extract-handwriting` responses (normalizes Unicharm Customer to `'Global Marketing'`, runs `autoDetectDepartmentWeb`, populates `Counter`, sets `Branch`/`branchrefcode`, fills `PickupPoint`/`DeliveryPoint`/`EwayBillDate`, forces `custrefcode`/`staxpaidby`/`dlvtype` to `''`).
* **`bindSearchableDropdownWeb(...)` / `initSearchableDropdownsWeb()`**: Powers inline live-filtering dropdowns directly inside input fields across `edit_customer`, `edit_vehtype`, `edit_goods`, `custom_customer`, `custom_dept`, `custom_counter`, `custom_product_type`, and `filterCustomer`.
* **`sanitizeEwbValidUptoWeb(val)`**: Strictly validates E-Way Bill `Valid Upto` calendar dates (`2000..2100`, rejecting placeholders like `N/A`/`-` and rollover dates like `31/02/2026`) to `DD-MM-YYYY` or `''`, kept strictly isolated from Driver DL `valid_upto` / `DrivingValidUpto`.
* **`navigateTo(screenId, options = {})`**: Supports `{ skipPopulate: true }` (used by `handleInvalidVerifyAndSave()`) so jumping back from Screen 4b to fix an empty/invalid Step 2 field preserves user-entered form data.
* **`syncEditFormToActiveItem()` & `syncCustomizationFormToActiveItem()`**: Synchronize all Step 2 and Screen 4b form values (including `_goods_manual`, `ShipmentNo`, `OrderNo`, `OrderDate`, `LoadingTime`, optional `edit_cngegst`, sanitized `edit_validupto`, and Driver DL `custom_license_valid`) to `activeItem.data` before navigation or validation checks.
* **`handleCustomizationBackToScanData()` & `saveAndVerifyFromCustomization()`**: Sync state before returning/validating, enforce all 17 `BNF_MANDATORY_FIELDS` (including strict 24-hour `LoadingTime` & `LoadingStartDate`), validate Customer/Department/Counter against masters, and apply selective red highlights without clearing inputs.
* **`autoFetchAndFillMasterDriverWeb()`**: Intentionally no-op (`driver_master.json` auto-fill disabled).
* **`executeGenerateExcel()` / `downloadAllMyExportedLrs()` / `generateClientExcelWorkbook()`**: Export **58-column** workbooks via backend (`client_source='web'`) or SheetJS offline fallback (`z: 'dd-mm-yyyy'` dates and `z: 'hh:mm'` native time cells).

---

## 7. Running & Testing the Web Component Locally

From the project root (`ocr_to_excel`):
```cmd
run_server.bat
```
or
```bash
.venv\Scripts\python.exe main.py
```
Then open `http://127.0.0.1:8000` (or `http://<LAN_IP>:8000` from another device on the LAN).

### Key Backend & Web Verification Tests
Run individual Web/Backend tests:
```bash
.venv\Scripts\python.exe -m unittest -v backend/test_date_format_fix.py backend/test_save_verify_and_field_fixes.py backend/test_four_requirements_backend.py backend/test_web_fixes.py backend/test_three_fixes_backend.py
```
Or run the unified root runner across all 11 Python + 44 Flutter tests:
```bash
.venv\Scripts\python.exe run_tests.py
```
* [`backend/test_save_verify_and_field_fixes.py`](../backend/test_save_verify_and_field_fixes.py): Verifies `_sanitize_ewb_valid_upto`, `_format_date_ddmmyyyy`, `_parse_to_time_obj`/`_format_time_hhmm` 24-hour `HH:MM` rules & `AM/PM` rejection, 58-column BNF export preservation with `hh:mm` time cells, mandatory `ShipmentNo`/`LoadingTime`/`Goods`, optional `ConsigneeGST`/`OrderNo`/`OrderDate`, and `#loading_time_picker_popup` DOM/JS behavior in `backend/static/index.html`.
* [`backend/test_date_format_fix.py`](../backend/test_date_format_fix.py): Verifies styles XML (`applyNumberFormat='1'`), all 8 native `dd-mm-yyyy` date columns, and `hh:mm` 24-hour `LoadingTime` (`Col 58`).
* [`backend/test_four_requirements_backend.py`](../backend/test_four_requirements_backend.py): Verifies 24-hour audit snapshot time formatting (`_format_snapshot_time`) and backend parity rules.
* [`backend/test_web_fixes.py`](../backend/test_web_fixes.py): Verifies Web-only Unicharm `"Global Marketing"` rules, `Branch` counter lookup, inline searchable dropdowns, and `/extract-handwriting` + workbook generation.
* [`backend/test_ewaybill_service.py`](../backend/test_ewaybill_service.py): Verifies mocked Easy Way Bill authentication/JWT/cooldown/retry rules, primary `GET /ewb/refreshEwb` -> conditional fallback `GET /ewb/data` matrix (including error `357`, `343`, `238`, `301`/`344`/`395`, `658`, `429` `Retry-After`), PDF-verified (`EasyWayBill_API_Doc_Dev_V18.0.pdf`) `vehicleDetails` road/In-Transit/`reasonCode=4` extraction and location enrichment (`fromPlace`/`toPlace`), canonical alias synchronization without injecting duplicate keys, preservation of existing `Customer Name *`/`Collection Station`/`Department Name`/`Counter`/`Branch` business rules, multi-EWB conflict agreement & partial retry OCR-restoration/manual-protection/save-reopen/Excel checks, expired & cancelled E-Way Bill warnings, pre-overwrite OCR preservation & verification, `shipToTradeName`/`ewayBillDate` fallbacks, concurrency 3/6 limits, 58-column multi-EWB + stale-alias Excel schema preservation (with location suffix stripping & `FTL -> F`), `/api/ewaybill/lookup` auth, and `backend/static/index.html` dynamic highlight & JS contract checks (`STEP2_INPUT_CONFIG` `fieldKey`, `syncSharedFieldAliasesWeb`, `getBnfFieldValue`, green borders, red mandatory priority, status box, refresh invalidation).

### Dynamic E-Way Bill Highlights, Multi-EWB Table & Status in Web UI
* `STEP2_INPUT_CONFIG` carries `fieldKey` alongside existing form metadata so `applyEwbHighlightsWeb()` and `handleEwbManualFieldChangeWeb()` apply `.ewb-field-highlight:not(.border-red-500)` dynamically from `ewaybill_enrichment.updated_fields` (including `orgrefcode`, `destrefcode`, `PickupPoint`, `DeliveryPoint`, `Vehicle No *`) and track `ewaybill_manual_fields` (including manual edits on non-green fields) + `ocr_field_values` across local & cloud save/reopen without extra verification badges or old-OCR popups.
* `syncSharedFieldAliasesWeb()` updates canonical keys (`orgrefcode`/`Origen`, `destrefcode`/`Destination`, `PickupPoint`, `DeliveryPoint`, `Vehicle No *`/`vehno`) and optional legacy aliases only if already present without creating duplicate keys, while `reconcileSharedEwbFieldsAfterRowFetchWeb()` (invoked from `fetchSingleEwbRowWeb()`) checks per-row `api_field_values` across successful rows to keep agreed values green, restore original `ocr_field_values` and remove green borders when multiple successful rows conflict, ignore failed retries alone, never overwrite `ewaybill_manual_fields`, and preserve `Customer Name *`, `Collection Station`, `Department Name`, `Counter`, and `Branch`.
* Tab 4 (`#tabContent_other`) renders the collapsible `#ewbDetailsCardWeb` (`E-Way Bill & Invoice Details`, plus an empty editable manual row when no EWB exists after removing the duplicate Invoice Value input from Cargo Details) backed by `ewaybill_enrichment.ewaybill_items` (`ewaybill_no`, `invoice_no`, `invoice_date`, `valid_upto`, `invoice_value`, `retry_count`, `retry_counts_by_ewb`), zero add/delete row buttons and no table summary footer, collapsed rows by default, expanded `2x2` detail drawers with calendar pickers and per-row green borders (`row.updated_fields`), preserved OCR values on API failure, non-blocking expired/cancelled warnings returned inside `row.message`, explicit compact claymorphism `Fetch`/`Retry` (`Loading...` while in-flight, disabled `Blocked` after 3 failed tries via `fetchSingleEwbRowWeb()`), live separated comma-joined multi-row `valgoods` updates, and hidden synced compatibility inputs (`edit_eway`, `edit_validupto`, `edit_invno`, `edit_invdt`).
* `sanitizeEwbValidUptoOrListWeb()`, `formatDateOrListDdMmYyyyWeb()`, `parseValidDateListWeb()`, and SheetJS export preserve single dates as native `dd-mm-yyyy` serials while writing multi-EWB comma-separated `EwayBillNo`, `InvoiceNo`, `ValidUpto`, and `InvoieDate` values as exact order-preserved text strings.
* `#ewaybillStatusBox` displays the status indicator next to `edit_ewaybilldt` in Basic Details (`renderEwaybillStatusWeb()`), `#ewaybillHighlightHint` shows `"Green border indicates information updated from E-Way Bill."`, and offline Tesseract fallback (`ml_fallback`) sets `status: 'offline'` (`E-Way Bill lookup unavailable offline`).
