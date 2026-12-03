import 'dart:io';
import 'package:excel/excel.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:shared_preferences/shared_preferences.dart';

import 'package:ocr_to_excel/config/document_schema.dart';
import 'package:ocr_to_excel/models/batch_item.dart';
import 'package:ocr_to_excel/models/extraction_result.dart';
import 'package:ocr_to_excel/services/excel_service.dart';
import 'package:ocr_to_excel/services/gemini_backend_service.dart';
import 'package:ocr_to_excel/services/image_service.dart';
import 'package:ocr_to_excel/services/master_data_service.dart';
import 'package:ocr_to_excel/services/ocr_service.dart';
import 'package:ocr_to_excel/services/permission_service.dart';
import 'package:ocr_to_excel/state/batch_controller.dart';
import 'package:ocr_to_excel/views/screens/customization_driver_screen.dart';
import 'package:ocr_to_excel/views/screens/edit_bilty_screen.dart';
import 'package:ocr_to_excel/views/widgets/searchable_master_picker_sheet.dart';

class _StubPermissionService extends PermissionService {}

class _StubImageService extends ImageService {}

class _StubOcrService extends OcrService {
  @override
  Future<void> dispose() async {}
}

class _PatanjaliMockGeminiService extends GeminiBackendService {
  final Map<String, String> payload;
  final String rawTextPayload;

  _PatanjaliMockGeminiService({
    required this.payload,
    this.rawTextPayload = '',
  });

  @override
  Future<ExtractionResult> extractHandwriting(
    String imagePath, {
    String? originalFileName,
    String? customPrompt,
    String? userId,
    String? userMobile,
    String? userName,
    String? sessionToken,
  }) async {
    return ExtractionResult.success(
      data: Map<String, String>.from(payload),
      missingFields: const [],
      rawText: rawTextPayload,
    );
  }

  @override
  Future<ExtractionResult> extractMultipleFiles(
    List<String> filePaths, {
    String? customPrompt,
    String? userId,
    String? userMobile,
    String? userName,
    String? sessionToken,
  }) async {
    return ExtractionResult.success(
      data: Map<String, String>.from(payload),
      missingFields: const [],
      rawText: rawTextPayload,
    );
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({
      'bnf_user_name': 'Test User',
      'bnf_user_mobile': '9876543210',
      'bnf_user_token': 'token_123',
    });
    MasterDataService.instance.setGoodsListForTesting([]);
    MasterDataService.instance.setPartyGstMapForTesting({});
    MasterDataService.instance.setVehicleTypesForTesting([
      '32 FT Open',
      '32 FT TRAULLA',
      '20 FT Open',
      'TAURUS',
    ]);
  });

  group('Requirement 1: Default Customer for Patanjali LRs (Android)', () {
    test('normalizePatanjaliCustomer detects exact variants & OCR typos safely', () {
      const target = 'Patanjali Parivahan Private Limited';

      final typoCases = <Map<String, dynamic>>[
        {'data': {'Customer Name *': 'PATANJALI FOODS LTD (OIL & SOYA)'}, 'raw': '', 'fn': ''},
        {'data': {'Customer Name *': 'Patanjli Foods Ltd'}, 'raw': '', 'fn': ''},
        {'data': {'Customer Name *': '', 'cngr *': 'Patnjali Parivahan'}, 'raw': '', 'fn': ''},
        {'data': {'Customer Name *': 'PATHANJALI AYURVED'}, 'raw': '', 'fn': ''},
        {'data': {'Customer Name *': '', 'cnge *': 'Patanjalli Depot'}, 'raw': '', 'fn': ''},
        {'data': {'Customer Name *': 'PATANGALI FOODS'}, 'raw': '', 'fn': ''},
        {'data': {'Customer Name *': 'Patanja1i Parivahan'}, 'raw': '', 'fn': ''},
        {'data': {'Customer Name *': '', 'cngr *': 'Ruchi Soya Industries Ltd'}, 'raw': '', 'fn': ''},
        {'data': {'Customer Name *': ''}, 'raw': 'Formerly RSIL plant note', 'fn': ''},
        {'data': {'Customer Name *': '', 'cngr *': 'Some Sender'}, 'raw': '', 'fn': 'patanjli_21349.pdf'},
      ];

      for (final c in typoCases) {
        final rec = Map<String, String>.from(c['data'] as Map);
        final changed = MasterDataService.normalizePatanjaliCustomer(
          rec,
          rawText: c['raw'] as String,
          fileName: c['fn'] as String,
        );
        expect(changed, isTrue, reason: 'Failed on case $c');
        expect(rec['Customer Name *'], target);
        expect(rec['Customer'], target);
      }

      // Non-Patanjali & similar unrelated words must NOT trigger false positives
      for (final safeName in ['PATNA LOGISTICS', 'PATIALA CARRIERS', 'PATAUDI HUB', 'HIMALAYA WELLNESS COMPANY']) {
        final rec = {'Customer Name *': safeName, 'cngr *': safeName};
        expect(MasterDataService.normalizePatanjaliCustomer(rec), isFalse);
        expect(rec['Customer Name *'], safeName);
      }

      // Manual explicit non-Patanjali customer override stays preserved
      final manualRec = {
        'Customer Name *': 'CUSTOM B2B ACCOUNT',
        'cngr *': 'PATANJALI FOODS LTD',
      };
      expect(MasterDataService.normalizePatanjaliCustomer(manualRec), isFalse);
      expect(manualRec['Customer Name *'], 'CUSTOM B2B ACCOUNT');
    });

    test('Single-file & multi-file Patanjali uploads populate default customer and preserve Excel format', () async {
      final tmpDir = await Directory.systemTemp.createTemp('patanjali_ctrl_');
      addTearDown(() async {
        if (tmpDir.existsSync()) await tmpDir.delete(recursive: true);
      });

      final im = img.Image(width: 40, height: 40);
      img.fill(im, color: img.ColorRgb8(240, 240, 240));
      final f1 = File('${tmpDir.path}/patanjli_page1.jpg')..writeAsBytesSync(img.encodeJpg(im));
      final f2 = File('${tmpDir.path}/patanjali_page2.jpg')..writeAsBytesSync(img.encodeJpg(im));

      final mock = _PatanjaliMockGeminiService(
        payload: {
          'grno (*)': '21349',
          'grdt *': '05/10/2026',
          'Customer Name *': 'PATANJALI FOODS LTD BISCUIT (Formerly RSIL)',
          'cngr *': 'PFL20 : PATANJLI FOODS LTD - INDORE',
          'cnge *': 'PATANJALI FOODS LIMITED, BANGALORE',
          'orgrefcode': 'INDORE',
          'destrefcode': 'BANGALORE',
          'Vehicle No *': 'RJ32GC5386',
          'Vehicle Type *': '32 FT Open',
        },
        rawTextPayload: 'PATANJLI PARIVAHAN C-NOTE',
      );

      final ctrl = BatchProcessingController(
        permissionService: _StubPermissionService(),
        imageService: _StubImageService(),
        ocrService: _StubOcrService(),
        geminiService: mock,
        useGeminiBackend: true,
      );
      addTearDown(ctrl.dispose);

      // 1. Single-file upload
      final singleOk = await ctrl.addFilePaths([f1.path]);
      expect(singleOk, isTrue);
      expect(ctrl.items.length, 1);
      expect(ctrl.items.first.record['Customer Name *'], 'Patanjali Parivahan Private Limited');
      expect(ctrl.items.first.record['cngrgstno *'], '07AAFCP1505P2Z8');

      // 2. Multi-file upload
      final mockMulti = _PatanjaliMockGeminiService(
        payload: {
          'grno (*)': '21350',
          'grdt *': '06/10/2026',
          'cngr *': 'PATHANJALI FOODS LTD',
          'orgrefcode': 'HYDERABAD',
          'destrefcode': 'DELHI',
          'Vehicle No *': 'RJ32GC5399',
        },
      );
      final ctrlMulti = BatchProcessingController(
        permissionService: _StubPermissionService(),
        imageService: _StubImageService(),
        ocrService: _StubOcrService(),
        geminiService: mockMulti,
        useGeminiBackend: true,
      );
      addTearDown(ctrlMulti.dispose);

      final multiOk = await ctrlMulti.addMultipleFilesAsSingleLr([f1.path, f2.path]);
      expect(multiOk, isTrue);
      expect(ctrlMulti.items.length, 1);
      expect(ctrlMulti.items.first.record['Customer Name *'], 'Patanjali Parivahan Private Limited');

      // 3. Excel output keeps 52 BNF columns & exports Customer correctly
      final itemForExcel = ctrl.items.first.copyWith(
        record: {
          ...ctrl.items.first.record,
          'Counter': 'DELHI',
          'freight  *': '12500',
        },
      );
      final bytes = ExcelService().generateExcelBytes(items: [itemForExcel], schema: DocumentSchema.grBnf);
      final excel = Excel.decodeBytes(bytes);
      final sheet = excel.tables['Sheet1']!;
      expect(sheet.maxColumns, 52);
      expect(sheet.cell(CellIndex.indexByColumnRow(columnIndex: 4, rowIndex: 1)).value?.toString(), 'Patanjali Parivahan Private Limited');
    });
  });

  group('Requirements 2, 3, 4: Searchable Master Data, Date Picker + Manual Entry & Valid Up To Placeholder (Android)', () {
    testWidgets('CustomizationDriverScreen provides search for Department, Counter, Product Type & date picker + Valid Up To placeholder', (tester) async {
      tester.view.physicalSize = const Size(900, 1800);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());

      final ctrl = BatchProcessingController(
        permissionService: _StubPermissionService(),
        imageService: _StubImageService(),
        ocrService: _StubOcrService(),
      );
      addTearDown(ctrl.dispose);

      final item = BatchItem(
        id: 'pat-ui-1',
        fileName: 'pat.jpg',
        imagePath: '/tmp/pat.jpg',
        status: BatchItemStatus.completed,
        createdAt: DateTime(2026, 11, 27),
        record: {
          'grno (*)': '21349',
          'grdt *': '27-11-2026',
          'Customer Name *': 'Patanjali Parivahan Private Limited',
          'cngr *': 'PATANJALI FOODS LTD',
          'cngrgstno *': '07AAFCP1505P2Z8',
          'cnge *': 'DEST RECEIVER',
          'cngegstno *': '29AABCP1234A1Z5',
          'Vehicle No *': 'RJ32GC5386',
          'Vehicle Type *': '32 FT Open',
          'Driver Name *': 'RAMESH',
          'Mobile no   *': '9876543210',
          'Liscense No *': 'RJ14 20200012345',
          'Valid Up to *': '',
          'freight  *': '12000',
        },
      );
      ctrl.addItemDirectly(item);

      await tester.pumpWidget(
        MaterialApp(home: CustomizationDriverScreen(item: item, controller: ctrl)),
      );
      await tester.pumpAndSettle();

      // Req 4: Valid Up To placeholder visible when field is empty
      final validFieldFinder = find.byWidgetPredicate(
        (w) => w is TextField && w.decoration?.hintText == 'Valid Up To',
      );
      expect(validFieldFinder, findsOneWidget);
      expect(find.byWidgetPredicate((w) => w is TextField && w.decoration?.hintText == 'DD/MM/YYYY'), findsNothing);

      // Req 2: Department searchable picker (search "HYD" -> "PATANJALI-HYDERABAD")
      await tester.tap(find.byKey(const Key('selector_custom_department')));
      await tester.pumpAndSettle();
      expect(find.byType(SearchableMasterPickerSheet), findsOneWidget);
      await tester.enterText(find.byKey(const Key('picker_search_custom_department')), 'HYD');
      await tester.pumpAndSettle();
      expect(find.text('PATANJALI-HYDERABAD'), findsOneWidget);
      await tester.tap(find.text('PATANJALI-HYDERABAD'));
      await tester.pumpAndSettle();

      // Req 2: Counter searchable picker (search "MUM" -> "MUMBAI 01")
      await tester.tap(find.byKey(const Key('selector_custom_counter')));
      await tester.pumpAndSettle();
      await tester.enterText(find.byKey(const Key('picker_search_custom_counter')), 'MUM');
      await tester.pumpAndSettle();
      await tester.tap(find.text('MUMBAI 01'));
      await tester.pumpAndSettle();

      // Req 2: Product Type searchable picker (search "PTL" -> "Surface-PTL")
      await tester.tap(find.byKey(const Key('selector_custom_product_type')));
      await tester.pumpAndSettle();
      await tester.enterText(find.byKey(const Key('picker_search_custom_product_type')), 'PTL');
      await tester.pumpAndSettle();
      await tester.tap(find.text('Surface-PTL'));
      await tester.pumpAndSettle();

      // Req 3: Driver Valid Up To supports BOTH manual entry AND date picker
      await tester.enterText(validFieldFinder, '15-08-2031');
      await tester.pump();
      expect(tester.widget<TextField>(validFieldFinder).controller?.text, '15-08-2031');

      final pickerBtn = find.byKey(const Key('custom_license_valid_picker_btn'));
      await tester.ensureVisible(pickerBtn);
      await tester.tap(pickerBtn);
      await tester.pumpAndSettle();
      expect(find.byType(DatePickerDialog), findsOneWidget);

      await tester.tap(find.text('OK'));
      await tester.pumpAndSettle();
      expect(tester.widget<TextField>(validFieldFinder).controller?.text, '15-08-2031');

      // Save & Verify persists searched selections + date cleanly
      await tester.ensureVisible(find.text('Save & Verify'));
      await tester.tap(find.text('Save & Verify'));
      await tester.pumpAndSettle();

      final saved = ctrl.items.first.record;
      expect(saved['Depatment Name'], 'PATANJALI-HYDERABAD');
      expect(saved['Counter'], 'MUMBAI 01');
      expect(saved['Product Type'], 'Surface-PTL');
      expect(saved['Valid Up to *'], '15-08-2031');
    });

    testWidgets('EditBiltyScreen date fields retain manual entry + DatePicker dialog and shared Vehicle Type search', (tester) async {
      tester.view.physicalSize = const Size(900, 1800);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());

      final ctrl = BatchProcessingController(
        permissionService: _StubPermissionService(),
        imageService: _StubImageService(),
        ocrService: _StubOcrService(),
      );
      addTearDown(ctrl.dispose);

      final item = BatchItem(
        id: 'edit-date-1',
        fileName: 'bilty.jpg',
        imagePath: '/tmp/bilty.jpg',
        status: BatchItemStatus.completed,
        createdAt: DateTime(2026, 11, 27),
        record: {
          'grno (*)': '30001',
          'grdt *': '20-11-2026',
          'Vehicle Type *': 'TAURUS',
        },
      );
      ctrl.addItemDirectly(item);

      await tester.pumpWidget(
        MaterialApp(home: EditBiltyScreen(item: item, controller: ctrl, initialTab: 3)),
      );
      await tester.pumpAndSettle();

      // Tab 4 Other Details has E-Way Bill Valid Upto and Invoice Date picker buttons
      expect(find.byIcon(Icons.calendar_today), findsNWidgets(2));
      await tester.tap(find.byIcon(Icons.calendar_today).first);
      await tester.pumpAndSettle();
      expect(find.byType(DatePickerDialog), findsOneWidget);
      await tester.tap(
        find.descendant(
          of: find.byType(DatePickerDialog),
          matching: find.text('OK'),
        ),
      );
      await tester.pumpAndSettle();

      // Switch to Tab 0 (Basic Details) to verify shared Vehicle Type picker still works identically
      await tester.tap(find.text('Basic Details'));
      await tester.pumpAndSettle();
      final vehPickerBtn = find.byKey(const Key('picker_btn_Vehicle Type *'));
      await tester.ensureVisible(vehPickerBtn);
      await tester.tap(vehPickerBtn);
      await tester.pumpAndSettle();
      expect(find.byType(SearchableMasterPickerSheet), findsOneWidget);
      await tester.enterText(find.byKey(const Key('picker_search_Vehicle Type *')), '32 FT O');
      await tester.pumpAndSettle();
      await tester.tap(find.text('32 FT Open'));
      await tester.pumpAndSettle();
      expect(find.widgetWithText(TextField, '32 FT Open'), findsOneWidget);
    });

    testWidgets('Department dropdown exposes full master list (not 5-6), supports scroll + search across all departments, and preserves customer filtering & validation', (tester) async {
      tester.view.physicalSize = const Size(900, 1800);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());

      final master = MasterDataService.instance;
      const patCust = 'Patanjali Parivahan Private Limited';
      final patOnly = master.getDepartmentsForCustomer(patCust);
      final allDepts = master.getAllDepartments();
      final dropdownOpts = master.getDepartmentDropdownOptions(patCust);

      // Existing customer-based filtering stays unchanged (6 for Patanjali) while dropdown exposes all unique departments
      expect(patOnly.length, 6);
      expect(allDepts.length, greaterThan(patOnly.length));
      expect(dropdownOpts.length, allDepts.length);
      expect(dropdownOpts.take(patOnly.length).toSet(), patOnly.toSet());
      expect(dropdownOpts, containsAll([
        'PATANJALI-HYDERABAD',
        'HIMALAYA-DELHI',
        'GLOBAL-BANGLORE',
        'HIMALAYA-ZIRAKPUR ',
      ]));
      expect(master.isDepartmentValid('HIMALAYA-DELHI', patCust), isTrue);
      expect(master.isDepartmentValid('CIPLA-MUMBAI', patCust), isFalse);

      final ctrl = BatchProcessingController(
        permissionService: _StubPermissionService(),
        imageService: _StubImageService(),
        ocrService: _StubOcrService(),
      );
      addTearDown(ctrl.dispose);

      final item = BatchItem(
        id: 'pat-dept-full-1',
        fileName: 'pat.jpg',
        imagePath: '/tmp/pat.jpg',
        status: BatchItemStatus.completed,
        createdAt: DateTime(2026, 11, 27),
        record: {
          'grno (*)': '21350',
          'grdt *': '27-11-2026',
          'Customer Name *': patCust,
          'cngr *': 'PATANJALI FOODS LTD',
          'cngrgstno *': '07AAFCP1505P2Z8',
          'cnge *': 'DEST RECEIVER',
          'cngegstno *': '29AABCP1234A1Z5',
          'Vehicle No *': 'RJ32GC5386',
          'Vehicle Type *': '32 FT Open',
          'Driver Name *': 'RAMESH',
          'Mobile no   *': '9876543210',
          'Liscense No *': 'RJ14 20200012345',
          'Valid Up to *': '15-08-2031',
          'Counter': 'MUMBAI 01',
          'freight  *': '12000',
        },
      );
      ctrl.addItemDirectly(item);

      await tester.pumpWidget(
        MaterialApp(home: CustomizationDriverScreen(item: item, controller: ctrl)),
      );
      await tester.pumpAndSettle();

      // Open Department picker with Patanjali selected -> shows full count, not 5-6
      await tester.tap(find.byKey(const Key('selector_custom_department')));
      await tester.pumpAndSettle();
      expect(find.byType(SearchableMasterPickerSheet), findsOneWidget);
      expect(find.text('Select Department (${allDepts.length})'), findsOneWidget);

      // Users can scroll through the full list and see non-Patanjali departments
      final sheetScrollable = find.descendant(
        of: find.byType(ListView),
        matching: find.byType(Scrollable),
      );
      expect(sheetScrollable, findsOneWidget);
      await tester.scrollUntilVisible(
        find.text('GLOBAL-BANGLORE'),
        200.0,
        scrollable: sheetScrollable,
      );
      await tester.pumpAndSettle();
      expect(find.text('GLOBAL-BANGLORE'), findsOneWidget);

      // Search works across the full Department list and selection passes strict Master Data validation
      await tester.enterText(find.byKey(const Key('picker_search_custom_department')), 'HIMALAYA-D');
      await tester.pumpAndSettle();
      final himalayaTile = find.widgetWithText(ListTile, 'HIMALAYA-DELHI');
      expect(himalayaTile, findsOneWidget);
      expect(find.widgetWithText(ListTile, 'PATANJALI-HYDERABAD'), findsNothing);
      await tester.tap(himalayaTile);
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.text('Save & Verify'));
      await tester.tap(find.text('Save & Verify'));
      await tester.pumpAndSettle();

      expect(ctrl.items.first.record['Depatment Name'], 'HIMALAYA-DELHI');
    });
  });
}
