import 'package:excel/excel.dart' as xl;
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:ocr_to_excel/config/document_schema.dart';
import 'package:ocr_to_excel/models/batch_item.dart';
import 'package:ocr_to_excel/models/extraction_result.dart';
import 'package:ocr_to_excel/services/excel_service.dart';
import 'package:ocr_to_excel/services/gemini_backend_service.dart';
import 'package:ocr_to_excel/services/ocr_service.dart';
import 'package:ocr_to_excel/state/batch_controller.dart';
import 'package:ocr_to_excel/views/screens/edit_bilty_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _StubOcrService extends OcrService {
  @override
  Future<void> dispose() async {}
}

class _FailCountingGeminiService extends GeminiBackendService {
  int lookupCalls = 0;

  @override
  Future<Map<String, dynamic>> lookupEwaybillDetails({
    required String ewaybillNo,
    required Map<String, String> currentData,
    List<String> manualFields = const [],
    Map<String, String> ocrFieldValues = const {},
    String? sessionToken,
  }) async {
    lookupCalls++;
    return {
      'success': true,
      'data': currentData,
      'ewaybill_enrichment': {
        'status': 'not_found',
        'message': 'E-Way Bill not found',
        'ewaybill_no': ewaybillNo,
        'ewaybill_items': [
          {
            'index': 1,
            'ewaybill_no': ewaybillNo,
            'status': 'not_found',
            'message': 'E-Way Bill not found',
            'updated_fields': const <String>[],
          },
        ],
      },
    };
  }
}

class _ScriptedEwbGeminiService extends GeminiBackendService {
  final List<Map<String, dynamic>> responses;
  final List<Map<String, dynamic>> recordedRequests = [];

  _ScriptedEwbGeminiService(this.responses);

  @override
  Future<Map<String, dynamic>> lookupEwaybillDetails({
    required String ewaybillNo,
    required Map<String, String> currentData,
    List<String> manualFields = const [],
    Map<String, String> ocrFieldValues = const {},
    String? sessionToken,
  }) async {
    recordedRequests.add({
      'ewaybill_no': ewaybillNo,
      'manual_fields': List<String>.from(manualFields),
      'ocr_field_values': Map<String, String>.from(ocrFieldValues),
    });
    if (responses.isEmpty) {
      return {'success': true, 'data': currentData, 'ewaybill_enrichment': {'status': 'server_error'}};
    }
    return responses.removeAt(0);
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('E-Way Bill Model & Excel Serialization', () {
    test('ExtractionResult & BatchItem serialize and restore metadata safely', () {
      final res = ExtractionResult.success(
        data: const {'grno (*)': 'LR-1', 'ewaybillno': '181234567890'},
        missingFields: const [],
        rawText: 'raw',
        ewaybillEnrichment: const {
          'status': 'success',
          'message': 'E-Way Bill details fetched successfully',
          'ewaybill_no': '181234567890',
          'updated_fields': ['cngr *', 'ewaybilldt'],
          'api_field_values': {'cngr *': 'ACME', 'ewaybilldt': '08-10-2026'},
        },
      );
      expect(res.ewaybillEnrichment?['status'], equals('success'));

      final item = BatchItem(
        id: 'ewb-1',
        imagePath: '/tmp/lr1.jpg',
        fileName: 'lr1.jpg',
        createdAt: DateTime(2026, 10, 8),
        record: const {'grno (*)': 'LR-1', 'ewaybillno': '181234567890'},
        ewaybillEnrichment: res.ewaybillEnrichment,
        ewaybillManualFields: const ['Vehicle No *'],
      );

      final roundLocal = BatchItem.fromLocalJson(item.toLocalJson());
      expect(roundLocal.ewaybillEnrichment?['updated_fields'], equals(['cngr *', 'ewaybilldt']));
      expect(roundLocal.ewaybillManualFields, equals(['Vehicle No *']));

      final roundCloud = BatchItem.fromCloudDoc(item.toCloudDoc());
      expect(roundCloud.ewaybillEnrichment?['status'], equals('success'));

      // Older saved record without metadata loads cleanly
      final legacy = BatchItem.fromLocalJson({
        'id': 'legacy-1',
        'imagePath': '/tmp/old.jpg',
        'fileName': 'old.jpg',
        'status': 'completed',
        'createdAt': DateTime(2026, 1, 1).toIso8601String(),
        'record': {'grno (*)': 'OLD-1'},
      });
      expect(legacy.ewaybillEnrichment, isNull);
      final normalizedLegacy = BatchItem.normalizeEwbEnrichment(
        legacy.ewaybillEnrichment,
        record: legacy.record,
      );
      expect(normalizedLegacy['status'], equals('missing_number'));
      expect(normalizedLegacy['updated_fields'], isEmpty);
    });

    test('Status metadata excludes comparison statuses and Excel export preserves 58 columns', () {
      expect(BatchItem.ewbStatusMeta.containsKey('mismatch'), isFalse);
      expect(BatchItem.ewbStatusMeta.containsKey('review_required'), isFalse);

      final item = BatchItem(
        id: 'ewb-xl-1',
        imagePath: '/tmp/xl.jpg',
        fileName: 'xl.jpg',
        createdAt: DateTime(2026, 10, 8),
        record: const {
          'grno (*)': 'LR-XL-1',
          'grdt *': '08-10-2026',
          'Customer Name *': 'Global Marketing',
          'cngr *': 'ACME LOGISTICS PVT LTD, MIDC - 410208',
          'cngrgstno *': '27AABCU9603R1ZM',
          'cnge *': 'APEX PHARMA DISTRIBUTORS, PEENYA - 560058',
          'cngegstno *': '29AAACB2894G1ZN',
          'Depatment Name': 'HIMALAYA-SILIGURI',
          'Counter': 'DELHI',
          'Vehicle No *': 'MH46BU5544',
          'Vehicle Type *': 'Market',
          'goods': 'Medicines',
          'Driver Name *': 'RAMESH',
          'Mobile no   *': '9876543210',
          'Liscense No *': 'DL-1234',
          'Valid Up to *': '31-12-2030',
          'Loading Start date *': '08-10-2026',
          'LoadingTime': '10:30',
          'ShipmentNo': 'SHP-1',
          'freight  *': '2200',
          'ewaybillno': '181234567890',
          'ewaybilldt': '08-10-2026',
          'Valid Upto': '12-10-2026',
          'invoiceno': 'INV-900',
          'invoiedt': '08-10-2026',
          'valgoods': '118000',
        },
        ewaybillEnrichment: const {
          'status': 'success',
          'message': 'E-Way Bill details fetched successfully',
          'ewaybill_no': '181234567890',
          'updated_fields': ['cngr *', 'ewaybilldt'],
        },
      );

      final bytes = ExcelService().generateExcelBytes(items: [item], schema: DocumentSchema.grBnf);
      final book = xl.Excel.decodeBytes(bytes);
      final sheet = book.tables[book.tables.keys.first]!;
      expect(sheet.maxColumns, equals(58));
      final headers = List.generate(
        58,
        (c) => sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: c, rowIndex: 0)).value?.toString() ?? '',
      );
      expect(headers.contains('ewaybill_enrichment'), isFalse);
      final cngrVal = sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: headers.indexOf('Consignor'), rowIndex: 1)).value?.toString();
      expect(cngrVal, equals('ACME LOGISTICS PVT LTD, MIDC - 410208'));
    });

    test('Multi-EWB Excel export preserves order, repeated dates, and separated row invoice values', () {
      expect(
        BatchItem.computeItemsTotalValgoods([
          {'ewb_no': '102564716297', 'invoiceno': '15037I26-001007', 'valgoods': '651591'},
          {'ewb_no': '142564716299', 'invoiceno': '15037I26-001006', 'valgoods': '261274'},
          {'ewb_no': '172564716298', 'invoiceno': '15037I26-001008', 'valgoods': '342849'},
        ]),
        equals('651591, 261274, 342849'),
      );
      expect(
        BatchItem.splitValgoodsList('12,55,714.00'),
        equals(['1255714']),
      );
      expect(
        BatchItem.splitValgoodsList('651591, 261274, 342849'),
        equals(['651591', '261274', '342849']),
      );
      expect(
        BatchItem.sanitizeEwbValidUptoOrList('13-10-2026, 10-12-2026, 13-10-2026'),
        equals('13-10-2026, 10-12-2026, 13-10-2026'),
      );

      final multiItem = BatchItem(
        id: 'ewb-multi-xl',
        imagePath: '/tmp/xlm.jpg',
        fileName: 'xlm.jpg',
        createdAt: DateTime(2026, 9, 29),
        record: const {
          'grno (*)': '29356',
          'grdt *': '29-09-2026',
          'Customer Name *': 'Global Marketing',
          'cngr *': 'Unicharm India Pvt Ltd.',
          'cnge *': 'GLOBAL MARKETING-PUNJAB TT',
          'Vehicle No *': 'RJ32GE4379',
          'freight  *': '2200',
          'ewaybillno': '102564716297, 142564716299, 172564716298',
          'ewaybilldt': '29-09-2026',
          'Valid Upto': '13-10-2026, 10-12-2026, 13-10-2026',
          'invoiceno': '15037I26-001007, 15037I26-001006, 15037I26-001008',
          'invoiedt': '29-09-2026, 29-09-2026, 29-09-2026',
          'valgoods': '651591, 261274, 342849',
        },
      );

      expect(BatchItem.resolveTransitDays(multiItem.record), equals('72'));

      final bytes = ExcelService().generateExcelBytes(items: [multiItem], schema: DocumentSchema.grBnf);
      final book = xl.Excel.decodeBytes(bytes);
      final sheet = book.tables[book.tables.keys.first]!;
      expect(sheet.maxColumns, equals(58));
      final headers = List.generate(
        58,
        (c) => sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: c, rowIndex: 0)).value?.toString() ?? '',
      );
      expect(
        sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: headers.indexOf('EwayBillNo'), rowIndex: 1)).value?.toString(),
        equals('102564716297, 142564716299, 172564716298'),
      );
      expect(
        sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: headers.indexOf('InvoiceNo'), rowIndex: 1)).value?.toString(),
        equals('15037I26-001007, 15037I26-001006, 15037I26-001008'),
      );
      expect(
        sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: headers.indexOf('ValidUpto'), rowIndex: 1)).value?.toString(),
        equals('13-10-2026, 10-12-2026, 13-10-2026'),
      );
      expect(
        sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: headers.indexOf('InvoieDate'), rowIndex: 1)).value?.toString(),
        equals('29-09-2026, 29-09-2026, 29-09-2026'),
      );
      expect(
        sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: headers.indexOf('ValueOfGoods'), rowIndex: 1)).value?.toString(),
        equals('651591, 261274, 342849'),
      );
    });
  });

  group('EditBiltyScreen Dynamic Green Borders & Status Widget', () {
    Future<BatchProcessingController> createController() async {
      SharedPreferences.setMockInitialValues({});
      return BatchProcessingController(ocrService: _StubOcrService());
    }

    Color? borderColorForField(WidgetTester tester, String fieldKey) {
      final tf = tester.widget<TextField>(find.byKey(Key('field_$fieldKey')));
      return tf.decoration?.enabledBorder?.borderSide.color;
    }

    testWidgets('Applies green borders dynamically from backend updated_fields and gives red mandatory priority', (tester) async {
      final controller = await createController();
      addTearDown(controller.dispose);

      final item = BatchItem(
        id: 'widget-1',
        imagePath: '/tmp/lr.jpg',
        fileName: 'lr.jpg',
        createdAt: DateTime(2026, 10, 8),
        record: const {
          'grno (*)': 'LR-101',
          'grdt *': '08-10-2026',
          'ewaybilldt': '08-10-2026',
          'Customer Name *': 'Global Marketing',
          'Vehicle No *': '', // empty mandatory field!
          'Vehicle Type *': 'Market',
          'cngr *': 'ACME LOGISTICS',
          'cngrgstno *': '27AABCU9603R1ZM',
          'cnge *': 'APEX PHARMA',
          'ewaybillno': '181234567890',
        },
        ewaybillEnrichment: const {
          'status': 'success',
          'message': 'E-Way Bill details fetched successfully',
          'ewaybill_no': '181234567890',
          // Includes empty mandatory Vehicle No * AND an arbitrary field `productcode`
          'updated_fields': ['ewaybilldt', 'Vehicle No *', 'cngr *', 'productcode'],
          'api_field_values': {
            'ewaybilldt': '08-10-2026',
            'cngr *': 'ACME LOGISTICS',
          },
        },
      );

      await tester.binding.setSurfaceSize(const Size(600, 900));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      await tester.pumpWidget(
        MaterialApp(home: EditBiltyScreen(item: item, controller: controller)),
      );
      await tester.pumpAndSettle();

      // Side-by-side status on >=420px screen
      expect(find.byKey(const Key('row_ewaybill_date_status')), findsOneWidget);
      expect(find.text('E-Way Bill details fetched successfully'), findsOneWidget);
      expect(find.text('Green border indicates information updated from E-Way Bill.'), findsOneWidget);

      // `ewaybilldt` gets green border; empty mandatory `Vehicle No *` keeps red border; `grno (*)` keeps default
      expect(borderColorForField(tester, 'ewaybilldt'), equals(const Color(0xFF10B981)));
      expect(borderColorForField(tester, 'Vehicle No *'), equals(const Color(0xFFEF4444)));
      expect(borderColorForField(tester, 'grno (*)'), equals(const Color(0xFFE2E8F0)));

      // Switch to Consignor / Consignee tab -> green border visible on `cngr *`
      await tester.ensureVisible(find.text('Consignor / Consignee'));
      await tester.tap(find.text('Consignor / Consignee'));
      await tester.pumpAndSettle();
      expect(borderColorForField(tester, 'cngr *'), equals(const Color(0xFF10B981)));

      // Tapping without changing text preserves green border
      await tester.tap(find.byKey(const Key('field_cngr *')));
      await tester.pumpAndSettle();
      expect(borderColorForField(tester, 'cngr *'), equals(const Color(0xFF10B981)));

      // Material manual edit on `cngr *` clears its green border while keeping text intact
      await tester.enterText(find.byKey(const Key('field_cngr *')), 'MANUAL CONSIGNOR');
      await tester.pumpAndSettle();
      expect(borderColorForField(tester, 'cngr *'), isNot(equals(const Color(0xFF10B981))));

      // Switch to Other Details -> `productcode` in backend `updated_fields` dynamically highlights green!
      await tester.ensureVisible(find.text('Other Details'));
      await tester.tap(find.text('Other Details'));
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.byKey(const Key('field_productcode')));
      expect(borderColorForField(tester, 'productcode'), equals(const Color(0xFF10B981)));

      // Changing E-Way Bill No. clears stale green borders & updates status to refresh_required
      await tester.enterText(find.byKey(const Key('ewb_row_0_ewb')), '999999999999');
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.text('Basic Details'));
      await tester.tap(find.text('Basic Details'));
      await tester.pumpAndSettle();
      expect(borderColorForField(tester, 'ewaybilldt'), isNot(equals(const Color(0xFF10B981))));
      expect(find.text('E-Way Bill details require refresh'), findsOneWidget);
    });

    testWidgets('Multi-EWB table expands/collapses without delete buttons or narrow-screen overflow', (tester) async {
      final controller = await createController();
      addTearDown(controller.dispose);

      final multiItem = BatchItem(
        id: 'widget-multi-1',
        imagePath: '/tmp/lrm.jpg',
        fileName: 'lrm.jpg',
        createdAt: DateTime(2026, 9, 29),
        record: const {
          'grno (*)': '29356',
          'grdt *': '29-09-2026',
          'ewaybilldt': '29-09-2026',
          'Customer Name *': 'Global Marketing',
          'Vehicle No *': 'RJ32GE4379',
          'Vehicle Type *': 'Market',
          'ewaybillno': '102564716297, 142564716299, 172564716298',
        },
        ewaybillEnrichment: const {
          'status': 'partial_success',
          'message': '1 of 3 E-Way Bills updated',
          'ewaybill_no': '102564716297, 142564716299, 172564716298',
          'updated_fields': ['ewaybillno', 'invoiceno'],
          'ewaybill_items': [
            {
              'index': 1,
              'ewaybill_no': '102564716297',
              'invoice_no': '',
              'invoice_date': '',
              'valid_upto': '',
              'invoice_value': '',
              'status': 'pending',
              'message': 'Pending',
              'updated_fields': [],
            },
            {
              'index': 2,
              'ewaybill_no': '142564716299',
              'invoice_no': '15037I26-001006',
              'invoice_date': '29-09-2026',
              'valid_upto': '10-12-2026',
              'invoice_value': '261274',
              'status': 'success',
              'message': 'Details fetched successfully',
              'updated_fields': ['invoice_no', 'invoice_date', 'valid_upto', 'invoice_value'],
            },
            {
              'index': 3,
              'ewaybill_no': '172564716298',
              'invoice_no': '',
              'invoice_date': '',
              'valid_upto': '',
              'invoice_value': '',
              'status': 'pending',
              'message': 'Pending',
              'updated_fields': [],
            },
          ],
        },
      );

      await tester.binding.setSurfaceSize(const Size(360, 800));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      await tester.pumpWidget(
        MaterialApp(home: EditBiltyScreen(item: multiItem, controller: controller, initialTab: 3)),
      );
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('ewb_details_section')), findsOneWidget);
      expect(find.text('3 E-Way Bills'), findsOneWidget);
      expect(find.byKey(const Key('ewb_table_summary')), findsNothing);
      expect(find.text('API data'), findsNothing);
      // Collapsed by default
      expect(find.byKey(const Key('ewb_row_0_details')), findsNothing);
      // Dynamic green border ONLY on row 1's invoice field
      final r1Inv = tester.widget<TextField>(find.byKey(const Key('ewb_row_1_invno')));
      expect(r1Inv.decoration?.enabledBorder?.borderSide.color, equals(const Color(0xFF10B981)));
      final r0Ewb = tester.widget<TextField>(find.byKey(const Key('ewb_row_0_ewb')));
      expect(r0Ewb.decoration?.enabledBorder?.borderSide.color, equals(const Color(0xFFCBD5E1)));

      // Expand row 0 cleanly without API call
      await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_0_chevron'))), alignment: 0.5);
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('ewb_row_0_chevron')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('ewb_row_0_details')), findsOneWidget);
      expect(find.byKey(const Key('ewb_row_0_invdt')), findsOneWidget);
      expect(find.byKey(const Key('ewb_row_0_invdt_picker')), findsOneWidget);
      expect(find.byKey(const Key('ewb_row_0_validupto')), findsOneWidget);
      expect(find.byKey(const Key('ewb_row_0_validupto_picker')), findsOneWidget);
      expect(find.byKey(const Key('ewb_row_0_valgoods')), findsOneWidget);

      // No + Add or Remove/Delete buttons are rendered in the EWB table
      expect(find.byKey(const Key('btn_add_ewb_row')), findsNothing);
      expect(find.byIcon(Icons.delete_outline), findsNothing);
      expect(find.byIcon(Icons.delete), findsNothing);
    });

    testWidgets('Narrow phone stacks E-Way Bill status below date without overflow and shows offline status', (tester) async {
      final controller = await createController();
      addTearDown(controller.dispose);

      final offlineItem = BatchItem(
        id: 'offline-1',
        imagePath: '/tmp/off.jpg',
        fileName: 'off.jpg',
        createdAt: DateTime(2026, 10, 8),
        ocrEngine: 'ml_fallback',
        record: const {'grno (*)': 'LR-OFF', 'grdt *': '08-10-2026'},
      );

      await tester.binding.setSurfaceSize(const Size(360, 800));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      await tester.pumpWidget(
        MaterialApp(home: EditBiltyScreen(item: offlineItem, controller: controller)),
      );
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('col_ewaybill_date_status')), findsOneWidget);
      expect(find.text('E-Way Bill lookup unavailable offline'), findsOneWidget);
      expect(find.byKey(const Key('btn_refresh_ewaybill')), findsNothing);
      expect(find.byKey(const Key('btn_fetch_ewaybill_other')), findsNothing);
    });

    testWidgets('Displays expired/cancelled warnings and preserved OCR data without clutter badges', (tester) async {
      final controller = await createController();
      addTearDown(controller.dispose);

      final item = BatchItem(
        id: 'warn-1',
        imagePath: '/tmp/warn.jpg',
        fileName: 'warn.jpg',
        createdAt: DateTime(2026, 12, 10),
        record: {
          'grno (*)': 'LR-32544',
          'grdt *': '28-09-2026',
          'Customer Name *': 'UNICHARM INDIA PVT. LTD.',
          'ewaybillno': '731674153876, 761674153875',
          'ewaybilldt': '27-09-2026',
          'Valid Upto': '29-09-2026, 29-09-2026',
          'invoiceno': '12608I26-001625, OCR-PRESERVED-2',
          'invoiedt': '27-09-2026, 27-09-2026',
          'valgoods': '2100451.00',
        },
        ewaybillEnrichment: const {
          'status': 'partial_success',
          'message': 'E-Way Bill details partially updated (This E-Way Bill has expired.)',
          'ewaybill_no': '731674153876, 761674153875',
          'updated_fields': ['ewaybillno', 'ewaybilldt', 'invoiceno'],
          'ewaybill_items': [
            {
              'index': 1,
              'ewaybill_no': '731674153876',
              'invoice_no': '12608I26-001625',
              'invoice_date': '27-09-2026',
              'valid_upto': '29-09-2026',
              'invoice_value': '869791',
              'status': 'success',
              'message': 'This E-Way Bill has expired.',
              'updated_fields': ['ewaybill_no', 'invoice_no', 'invoice_date', 'valid_upto', 'invoice_value'],
            },
            {
              'index': 2,
              'ewaybill_no': '761674153875',
              'invoice_no': 'OCR-PRESERVED-2',
              'invoice_date': '27-09-2026',
              'valid_upto': '29-09-2026',
              'invoice_value': '',
              'status': 'server_error',
              'message': 'Could not retrieve E-Way Bill details from NIC',
              'updated_fields': [],
            },
          ],
        },
      );

      await tester.binding.setSurfaceSize(const Size(380, 820));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      await tester.pumpWidget(
        MaterialApp(home: EditBiltyScreen(item: item, controller: controller, initialTab: 3)),
      );
      await tester.pumpAndSettle();

      // Preserved OCR value in row 1 without green border; table footer bar removed
      expect(find.byKey(const Key('ewb_table_summary')), findsNothing);
      expect(find.text('API data'), findsNothing);
      final r0Inv = tester.widget<TextField>(find.byKey(const Key('ewb_row_0_invno')));
      expect(r0Inv.decoration?.enabledBorder?.borderSide.color, equals(const Color(0xFF10B981)));
      final r1Inv = tester.widget<TextField>(find.byKey(const Key('ewb_row_1_invno')));
      expect(r1Inv.controller?.text, equals('OCR-PRESERVED-2'));
      expect(r1Inv.decoration?.enabledBorder?.borderSide.color, equals(const Color(0xFFCBD5E1)));

      // Expand row 0 -> shows expired warning in API Status without extra badges
      await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_0_chevron'))), alignment: 0.5);
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('ewb_row_0_chevron')));
      await tester.pumpAndSettle();
      expect(find.text('This E-Way Bill has expired.'), findsOneWidget);
      expect(find.textContaining('Updated from EWB API'), findsNothing);
      expect(find.text('Verified'), findsNothing);
    });

    testWidgets('Incomplete or unreadable EWB on LR allows manual entry while preserving OCR invoice', (tester) async {
      final controller = await createController();
      addTearDown(controller.dispose);

      final item33119 = BatchItem(
        id: 'lr-33119',
        imagePath: '/tmp/33119.jpg',
        fileName: '33119.pdf',
        createdAt: DateTime(2026, 9, 4),
        record: const {
          'grno (*)': '33119',
          'grdt *': '04-09-2026',
          'Customer Name *': 'HIMALAYA WELLNESS COMPANY',
          'invoiceno': 'SM 2627/0811',
          'invoiedt': '04-09-2026',
          'valgoods': '1577070.00',
          'ewaybillno': '',
        },
        ewaybillEnrichment: const {
          'status': 'missing_number',
          'message': 'E-Way Bill number not available',
          'ewaybill_no': '',
          'updated_fields': [],
          'ewaybill_items': [],
        },
      );

      await tester.binding.setSurfaceSize(const Size(500, 900));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      await tester.pumpWidget(
        MaterialApp(home: EditBiltyScreen(item: item33119, controller: controller, initialTab: 3)),
      );
      await tester.pumpAndSettle();

      // Fallback row renders empty editable EWB input with OCR invoice preserved
      expect(find.byKey(const Key('ewb_row_0_ewb')), findsOneWidget);
      final invField = tester.widget<TextField>(find.byKey(const Key('ewb_row_0_invno')));
      expect(invField.controller?.text, equals('SM 2627/0811'));

      // Operator manually completes the 12-digit E-Way Bill number -> enables Fetch in expanded drawer
      await tester.enterText(find.byKey(const Key('ewb_row_0_ewb')), '212280441234');
      await tester.pumpAndSettle();
      await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_0_chevron'))), alignment: 0.5);
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('ewb_row_0_chevron')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('ewb_row_0_fetch_btn')), findsOneWidget);
    });

    testWidgets('Action button shows compact loading indicator while row API request is loading', (tester) async {
      final controller = await createController();
      addTearDown(controller.dispose);

      final loadingItem = BatchItem(
        id: 'loading-1',
        imagePath: '/tmp/l.jpg',
        fileName: 'l.jpg',
        createdAt: DateTime(2026, 12, 10),
        record: const {
          'grno (*)': 'LR-L1',
          'grdt *': '10-12-2026',
          'Customer Name *': 'UNICHARM',
          'ewaybillno': '102564021724',
        },
        ewaybillEnrichment: const {
          'status': 'loading',
          'message': 'Fetching details...',
          'ewaybill_no': '102564021724',
          'updated_fields': [],
          'ewaybill_items': [
            {
              'index': 1,
              'ewaybill_no': '102564021724',
              'invoice_no': '',
              'invoice_date': '',
              'valid_upto': '',
              'invoice_value': '',
              'status': 'loading',
              'message': 'Fetching details...',
              'updated_fields': [],
              'expanded': true,
            },
          ],
        },
      );

      await tester.binding.setSurfaceSize(const Size(360, 800));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      await tester.pumpWidget(
        MaterialApp(home: EditBiltyScreen(item: loadingItem, controller: controller, initialTab: 3)),
      );
      await tester.pump();

      final btn = tester.widget<InkWell>(find.byKey(const Key('ewb_row_0_fetch_btn')));
      expect(btn.onTap, isNull);
      expect(find.descendant(of: find.byKey(const Key('ewb_row_0_fetch_btn')), matching: find.byType(CircularProgressIndicator)), findsOneWidget);
      expect(find.descendant(of: find.byKey(const Key('ewb_row_0_fetch_btn')), matching: find.text('Loading...')), findsOneWidget);
    });

    testWidgets('Blocks both Retry and Fetch after 3 failed tries without error loops', (tester) async {
      SharedPreferences.setMockInitialValues({});
      final failGemini = _FailCountingGeminiService();
      final controller = BatchProcessingController(
        ocrService: _StubOcrService(),
        geminiService: failGemini,
      );
      addTearDown(controller.dispose);

      final item = BatchItem(
        id: 'retry-cap-1',
        imagePath: '/tmp/rc.jpg',
        fileName: 'rc.jpg',
        createdAt: DateTime(2026, 12, 10),
        record: const {
          'grno (*)': 'LR-RC1',
          'grdt *': '10-12-2026',
          'Customer Name *': 'UNICHARM',
          'ewaybillno': '731674153876',
        },
        ewaybillEnrichment: const {
          'status': 'not_found',
          'message': 'E-Way Bill not found',
          'ewaybill_no': '731674153876',
          'updated_fields': [],
          'ewaybill_items': [
            {
              'index': 1,
              'ewaybill_no': '731674153876',
              'invoice_no': '',
              'invoice_date': '',
              'valid_upto': '',
              'invoice_value': '',
              'status': 'not_found',
              'message': 'E-Way Bill not found',
              'updated_fields': [],
              'expanded': true,
            },
          ],
        },
      );

      await tester.binding.setSurfaceSize(const Size(390, 844));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      await tester.pumpWidget(
        MaterialApp(home: EditBiltyScreen(item: item, controller: controller, initialTab: 3)),
      );
      await tester.pumpAndSettle();

      Future<void> tapActionBtn() async {
        final btnFinder = find.byKey(const Key('ewb_row_0_fetch_btn'));
        await Scrollable.ensureVisible(tester.element(btnFinder), alignment: 0.5);
        await tester.pumpAndSettle();
        await tester.tap(btnFinder);
        await tester.pumpAndSettle();
      }

      // 3 retries -> Attempt 1/3, Attempt 2/3, then Blocked after 3 tries
      await tapActionBtn();
      expect(failGemini.lookupCalls, equals(1));
      expect(find.textContaining('Attempt 1/3'), findsOneWidget);

      await tapActionBtn();
      expect(failGemini.lookupCalls, equals(2));
      expect(find.textContaining('Attempt 2/3'), findsOneWidget);

      await tapActionBtn();
      expect(failGemini.lookupCalls, equals(3));
      expect(find.textContaining('Blocked after 3 tries'), findsOneWidget);
      expect(find.descendant(of: find.byKey(const Key('ewb_row_0_fetch_btn')), matching: find.text('Blocked')), findsOneWidget);
      final blockedBtn = tester.widget<InkWell>(find.byKey(const Key('ewb_row_0_fetch_btn')));
      expect(blockedBtn.onTap, isNull);

      // Tapping blocked button makes 0 calls
      await tapActionBtn();
      expect(failGemini.lookupCalls, equals(3));

      // Editing EWB text away and back to same blocked EWB keeps Fetch blocked
      await tester.enterText(find.byKey(const Key('ewb_row_0_ewb')), '731674153877');
      await tester.pumpAndSettle();
      expect(find.descendant(of: find.byKey(const Key('ewb_row_0_fetch_btn')), matching: find.text('Fetch')), findsOneWidget);
      await tester.enterText(find.byKey(const Key('ewb_row_0_ewb')), '731674153876');
      await tester.pumpAndSettle();
      expect(find.descendant(of: find.byKey(const Key('ewb_row_0_fetch_btn')), matching: find.text('Blocked')), findsOneWidget);
      expect(failGemini.lookupCalls, equals(3));
    });

    testWidgets('Cargo Details removes duplicate Declared/Invoice Value while Other Details edits persist, reopen, and export', (tester) async {
      final controller = await createController();
      addTearDown(controller.dispose);

      // OCR-only valgoods with no EWB number or API data still creates an editable row in Other Details
      final fallbackOcrOnly = BatchItem.buildEwbItemsFallback(
        const {'grno (*)': 'LR-OCR-ONLY', 'valgoods': '450000'},
        null,
      );
      expect(fallbackOcrOnly.length, equals(1));
      expect(fallbackOcrOnly.first['invoice_value'], equals('450000'));

      final multiItem = BatchItem(
        id: 'cargo-dedup-1',
        imagePath: '/tmp/dedup.jpg',
        fileName: 'dedup.jpg',
        createdAt: DateTime(2026, 9, 29),
        record: const {
          'grno (*)': '29356',
          'grdt *': '29-09-2026',
          'Customer Name *': 'Global Marketing',
          'orgrefcode': 'TADA',
          'destrefcode': 'TEPLA',
          'Vehicle No *': 'RJ32GE4379',
          'Vehicle Type *': 'Market',
          'Driver Name *': 'Raju',
          'Mobile no   *': '9999999999',
          'Liscense No *': 'DL1234',
          'Valid Up to *': '01-01-2030',
          'Loading Start date *': '29-09-2026',
          'LoadingTime': '12:00',
          'cngr *': 'Unicharm India Pvt Ltd.',
          'cnge *': 'GLOBAL MARKETING-PUNJAB TT',
          'goods': 'MIX GOODS',
          'freight  *': '1200',
          'ewaybillno': '102564716297, 142564716299',
          'invoiceno': 'INV-1, INV-2',
          'valgoods': '651591',
        },
        ewaybillEnrichment: const {
          'status': 'partial_success',
          'message': 'Partial',
          'ewaybill_no': '102564716297, 142564716299',
          'updated_fields': ['invoiceno', 'valgoods'],
          'ewaybill_items': [
            {
              'index': 1,
              'ewaybill_no': '102564716297',
              'invoice_no': 'INV-1',
              'invoice_date': '29-09-2026',
              'valid_upto': '13-10-2026',
              'invoice_value': '651591',
              'status': 'success',
              'message': 'Details fetched successfully',
              'updated_fields': ['invoice_no', 'invoice_value'],
            },
            {
              'index': 2,
              'ewaybill_no': '142564716299',
              'invoice_no': 'INV-2',
              'invoice_date': '29-09-2026',
              'valid_upto': '10-12-2026',
              'invoice_value': '',
              'status': 'not_found',
              'message': 'E-Way Bill not found',
              'updated_fields': [],
            },
          ],
        },
      );
      controller.addItemDirectly(multiItem);

      await tester.binding.setSurfaceSize(const Size(500, 900));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      await tester.pumpWidget(
        MaterialApp(home: EditBiltyScreen(item: multiItem, controller: controller, initialTab: 2)),
      );
      await tester.pumpAndSettle();

      // Cargo Details must NOT display Declared Value / Invoice Value
      expect(find.text('Cargo, Packaging & Seal Details'), findsOneWidget);
      expect(find.text('Declared Value (₹)'), findsNothing);
      expect(find.text('Invoice Value (₹)'), findsNothing);
      expect(find.byKey(const Key('row_loading_date_time')), findsOneWidget);

      // Switch to Other Details -> expand both rows -> verify green border on API row & manual edit on failed row
      await tester.ensureVisible(find.text('Other Details'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Other Details'));
      await tester.pumpAndSettle();
      await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_0_chevron'))), alignment: 0.5);
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('ewb_row_0_chevron')));
      await tester.pumpAndSettle();
      final row0ValField = tester.widget<TextField>(find.byKey(const Key('ewb_row_0_valgoods')));
      expect(row0ValField.decoration?.enabledBorder?.borderSide.color, equals(const Color(0xFF10B981)));

      await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_1_chevron'))), alignment: 0.5);
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('ewb_row_1_chevron')));
      await tester.pumpAndSettle();
      await tester.enterText(find.byKey(const Key('ewb_row_1_valgoods')), '261274');
      await tester.pumpAndSettle();

      // Switch to Cargo Details and back to Other Details -> value preserved
      await tester.ensureVisible(find.text('Cargo Details'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Cargo Details'));
      await tester.pumpAndSettle();
      expect(find.text('Declared Value (₹)'), findsNothing);
      await tester.ensureVisible(find.text('Other Details'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Other Details'));
      await tester.pumpAndSettle();
      final row1ValField = tester.widget<TextField>(find.byKey(const Key('ewb_row_1_valgoods')));
      expect(row1ValField.controller?.text, equals('261274'));

      // Next: Master Data saves updated item into controller
      await tester.tap(find.text('Next: Master Data'));
      await tester.pumpAndSettle();

      final savedItem = controller.items.firstWhere((e) => e.id == 'cargo-dedup-1');
      expect(savedItem.record['valgoods'], equals('651591, 261274'));

      // Reopen LR in a fresh EditBiltyScreen (from serialized local JSON) -> preserved manual Invoice Value in Other Details
      final restoredItem = BatchItem.fromLocalJson(savedItem.toLocalJson());
      await tester.pumpWidget(
        MaterialApp(
          key: const Key('reopened_app'),
          home: EditBiltyScreen(
            key: const Key('reopened_edit'),
            item: restoredItem,
            controller: controller,
            initialTab: 3,
          ),
        ),
      );
      await tester.pumpAndSettle();
      if (find.byKey(const Key('ewb_row_1_valgoods')).evaluate().isEmpty) {
        await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_1_chevron'))), alignment: 0.5);
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const Key('ewb_row_1_chevron')));
        await tester.pumpAndSettle();
      }
      final reopenedRow1Val = tester.widget<TextField>(find.byKey(const Key('ewb_row_1_valgoods')));
      expect(reopenedRow1Val.controller?.text, equals('261274'));

      // Export 58-column Excel and inspect ValueOfGoods
      final xlBytes = ExcelService().generateExcelBytes(items: [savedItem], schema: DocumentSchema.grBnf);
      final decoded = xl.Excel.decodeBytes(xlBytes);
      final sheet = decoded.sheets['Sheet1']!;
      expect(sheet.maxColumns, equals(58));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 50, rowIndex: 0)).value?.toString(), equals('ValueOfGoods'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 50, rowIndex: 1)).value?.toString(), equals('651591, 261274'));
    });

    testWidgets('Empty EWB & invoice record displays one editable row counted as 0 E-Way Bills, avoids API call, saves & exports', (tester) async {
      SharedPreferences.setMockInitialValues({});
      final countingGemini = _FailCountingGeminiService();
      final controller = BatchProcessingController(
        ocrService: _StubOcrService(),
        geminiService: countingGemini,
      );
      addTearDown(controller.dispose);

      final emptyInvoiceItem = BatchItem(
        id: 'empty-inv-1',
        imagePath: '/tmp/empty_inv.jpg',
        fileName: 'empty_inv.jpg',
        createdAt: DateTime(2026, 12, 10),
        record: const {
          'grno (*)': 'LR-NO-EWB',
          'grdt *': '10-12-2026',
          'Customer Name *': 'Global Marketing',
          'Vehicle No *': 'RJ32GE4379',
          'Vehicle Type *': 'Market',
          'Driver Name *': 'Raju',
          'Mobile no   *': '9999999999',
          'Liscense No *': 'DL1234',
          'Valid Up to *': '01-01-2030',
          'Loading Start date *': '10-12-2026',
          'LoadingTime': '12:00',
          'cngr *': 'Unicharm India Pvt Ltd.',
          'cnge *': 'GLOBAL MARKETING-PUNJAB TT',
          'goods': 'MIX GOODS',
          'freight  *': '1200',
        },
        ewaybillEnrichment: null,
      );
      controller.addItemDirectly(emptyInvoiceItem);

      await tester.binding.setSurfaceSize(const Size(500, 900));
      addTearDown(() => tester.binding.setSurfaceSize(null));

      await tester.pumpWidget(
        MaterialApp(home: EditBiltyScreen(item: emptyInvoiceItem, controller: controller, initialTab: 2)),
      );
      await tester.pumpAndSettle();

      // Cargo Details still has no Invoice/Declared Value
      expect(find.text('Declared Value (₹)'), findsNothing);
      expect(find.text('Invoice Value (₹)'), findsNothing);

      // Switch to Other Details -> 1 empty editable row, badge reads '0 E-Way Bills', no Fetch button
      await tester.ensureVisible(find.text('Other Details'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Other Details'));
      await tester.pumpAndSettle();

      expect(find.text('0 E-Way Bills'), findsOneWidget);
      expect(find.text('No E-Way Bills extracted.'), findsNothing);
      expect(find.byKey(const Key('ewb_row_0_ewb')), findsOneWidget);
      expect(find.byKey(const Key('ewb_row_0_invno')), findsOneWidget);

      await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_0_chevron'))), alignment: 0.5);
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('ewb_row_0_chevron')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('ewb_row_0_invdt')), findsOneWidget);
      expect(find.byKey(const Key('ewb_row_0_validupto')), findsOneWidget);
      expect(find.byKey(const Key('ewb_row_0_valgoods')), findsOneWidget);
      expect(find.byKey(const Key('ewb_row_0_fetch_btn')), findsNothing);

      // Manual entry of Invoice No., Invoice Date, and Invoice Value without EWB No -> 0 API calls
      await tester.enterText(find.byKey(const Key('ewb_row_0_invno')), 'MAN-INV-1');
      await tester.enterText(find.byKey(const Key('ewb_row_0_invdt')), '10-12-2026');
      await tester.enterText(find.byKey(const Key('ewb_row_0_valgoods')), '48500');
      await tester.pumpAndSettle();
      expect(countingGemini.lookupCalls, equals(0));
      expect(find.text('1 E-Way Bill'), findsOneWidget);

      // Save via Next: Master Data
      await tester.tap(find.text('Next: Master Data'));
      await tester.pumpAndSettle();

      final savedItem = controller.items.firstWhere((e) => e.id == 'empty-inv-1');
      expect(savedItem.record['ewaybillno'] ?? '', isEmpty);
      expect(savedItem.record['invoiceno'], equals('MAN-INV-1'));
      expect(savedItem.record['invoiedt'], equals('10-12-2026'));
      expect(savedItem.record['valgoods'], equals('48500'));
      expect(countingGemini.lookupCalls, equals(0));

      // Reopen LR from serialized local JSON
      final restored = BatchItem.fromLocalJson(savedItem.toLocalJson());
      await tester.pumpWidget(
        MaterialApp(
          key: const Key('reopened_empty_app'),
          home: EditBiltyScreen(
            key: const Key('reopened_empty_edit'),
            item: restored,
            controller: controller,
            initialTab: 3,
          ),
        ),
      );
      await tester.pumpAndSettle();
      expect(tester.widget<TextField>(find.byKey(const Key('ewb_row_0_invno'))).controller?.text, equals('MAN-INV-1'));
      if (find.byKey(const Key('ewb_row_0_valgoods')).evaluate().isEmpty) {
        await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_0_chevron'))), alignment: 0.5);
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const Key('ewb_row_0_chevron')));
        await tester.pumpAndSettle();
      }
      expect(tester.widget<TextField>(find.byKey(const Key('ewb_row_0_invdt'))).controller?.text, equals('10-12-2026'));
      expect(tester.widget<TextField>(find.byKey(const Key('ewb_row_0_valgoods'))).controller?.text, equals('48500'));

      // Export 58-column Excel and inspect manual invoice values
      final xlBytes = ExcelService().generateExcelBytes(items: [savedItem], schema: DocumentSchema.grBnf);
      final decoded = xl.Excel.decodeBytes(xlBytes);
      final sheet = decoded.sheets['Sheet1']!;
      expect(sheet.maxColumns, equals(58));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 45, rowIndex: 0)).value?.toString(), equals('EwayBillNo'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 45, rowIndex: 1)).value?.toString() ?? '', isEmpty);
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 48, rowIndex: 0)).value?.toString(), equals('InvoiceNo'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 48, rowIndex: 1)).value?.toString(), equals('MAN-INV-1'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 49, rowIndex: 0)).value?.toString(), equals('InvoieDate'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 49, rowIndex: 1)).value?.toString(), contains('2026-12-10'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 50, rowIndex: 0)).value?.toString(), equals('ValueOfGoods'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 50, rowIndex: 1)).value?.toString(), equals('48500'));
    });

    testWidgets('751674273688 location and vehicle API green borders, manual edit mirror, save/reopen, and 58-col Excel', (tester) async {
      tester.view.physicalSize = const Size(1200, 2600);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.resetPhysicalSize);

      final controller = BatchProcessingController(
        ocrService: _StubOcrService(),
      );
      addTearDown(controller.dispose);

      final item = BatchItem(
        id: 'ewb-751674273688-loc-veh',
        fileName: '751674273688.pdf',
        imagePath: '/tmp/751674273688.pdf',
        status: BatchItemStatus.completed,
        createdAt: DateTime(2026, 9, 28),
        record: {
          'grno (*)': '32549',
          'grdt *': '28-09-2026',
          'Customer Name *': 'Global Marketing',
          'orgrefcode': 'Neemrana',
          'Origen': 'Neemrana',
          'destrefcode': 'Rajpura',
          'Destination': 'Rajpura',
          'PickupPoint': 'Neemrana',
          'DeliveryPoint': 'Rajpura',
          'Vehicle No *': 'NL01AF1465',
          'vehno': 'NL01AF1465',
          'Vehicle Type *': '32 FT Open',
          'cngr *': 'Unicharm India Pvt Ltd.',
          'cngrgstno *': '08AABCU0113A1Z7',
          'cnge *': 'GLOBAL MARKETING-PUNJAB TT',
          'cngegstno *': '03AJYPK4522G1Z5',
          'ewaybillno': '751674273688',
          'ewaybilldt': '28-09-2026',
          'Valid Upto': '10-12-2026',
          'invoiceno': '12608I26-001645',
          'invoiedt': '28-09-2026',
          'valgoods': '1335493.00',
          'freight  *': '1200',
        },
        ewaybillEnrichment: {
          'status': 'success',
          'message': 'E-Way Bill details fetched successfully',
          'ewaybill_no': '751674273688',
          'updated_fields': [
            'ewaybilldt',
            'cngr *',
            'cngrgstno *',
            'cnge *',
            'cngegstno *',
            'orgrefcode',
            'destrefcode',
            'PickupPoint',
            'DeliveryPoint',
            'Vehicle No *',
            'Valid Upto',
            'invoiceno',
            'invoiedt',
            'valgoods',
          ],
          'api_field_values': {
            'orgrefcode': 'Neemrana',
            'destrefcode': 'Rajpura',
            'PickupPoint': 'Neemrana',
            'DeliveryPoint': 'Rajpura',
            'Vehicle No *': 'NL01AF1465',
          },
          'ewaybill_items': [
            {
              'ewaybill_no': '751674273688',
              'invoice_no': '12608I26-001645',
              'invoice_date': '28-09-2026',
              'valid_upto': '10-12-2026',
              'invoice_value': '1335493.00',
              'status': 'success',
              'updated_fields': ['invoice_no', 'invoice_date', 'valid_upto', 'invoice_value'],
            }
          ],
        },
      );
      controller.addItemDirectly(item);

      await tester.pumpWidget(
        MaterialApp(
          home: EditBiltyScreen(
            item: item,
            controller: controller,
            initialTab: 0,
          ),
        ),
      );
      await tester.pumpAndSettle();

      Color? borderColorFor(String key) {
        final tf = tester.widget<TextField>(find.byKey(Key('field_$key')));
        return tf.decoration?.enabledBorder?.borderSide.color;
      }

      expect(tester.widget<TextField>(find.byKey(const Key('field_orgrefcode'))).controller?.text, equals('Neemrana'));
      expect(tester.widget<TextField>(find.byKey(const Key('field_destrefcode'))).controller?.text, equals('Rajpura'));
      expect(tester.widget<TextField>(find.byKey(const Key('field_PickupPoint'))).controller?.text, equals('Neemrana'));
      expect(tester.widget<TextField>(find.byKey(const Key('field_DeliveryPoint'))).controller?.text, equals('Rajpura'));
      expect(tester.widget<TextField>(find.byKey(const Key('field_Vehicle No *'))).controller?.text, equals('NL01AF1465'));
      expect(tester.widget<TextField>(find.byKey(const Key('field_Customer Name *'))).controller?.text, equals('Global Marketing'));

      for (final k in const ['orgrefcode', 'destrefcode', 'PickupPoint', 'DeliveryPoint', 'Vehicle No *']) {
        expect(borderColorFor(k), equals(const Color(0xFF10B981)), reason: '$k should have emerald border');
      }

      // Manually edit Origin Station -> clears green border on Origin Station & mirrored Pickup Point
      await tester.enterText(find.byKey(const Key('field_orgrefcode')), 'JAIPUR');
      await tester.pumpAndSettle();

      expect(tester.widget<TextField>(find.byKey(const Key('field_PickupPoint'))).controller?.text, equals('JAIPUR'));
      expect(borderColorFor('orgrefcode'), isNot(equals(const Color(0xFF10B981))));
      expect(borderColorFor('PickupPoint'), isNot(equals(const Color(0xFF10B981))));
      expect(borderColorFor('destrefcode'), equals(const Color(0xFF10B981)));
      expect(borderColorFor('Vehicle No *'), equals(const Color(0xFF10B981)));

      // Persist changes via UI Next/Save flow & verify cloud/local round-trip
      await tester.tap(find.text('Next'));
      await tester.pumpAndSettle();
      final savedItem = controller.items.firstWhere((i) => i.id == item.id);
      expect(savedItem.record['orgrefcode'], equals('JAIPUR'));
      expect(savedItem.record['Origen'], equals('JAIPUR'));
      expect(savedItem.record['PickupPoint'], equals('JAIPUR'));
      expect(savedItem.ewaybillManualFields, containsAll(['orgrefcode', 'PickupPoint']));

      final restoredLocal = BatchItem.fromLocalJson(savedItem.toLocalJson());
      final restoredCloud = BatchItem.fromCloudDoc(restoredLocal.toCloudDoc());
      expect(restoredCloud.ewaybillManualFields, containsAll(['orgrefcode', 'PickupPoint']));
      expect(restoredCloud.record['Origen'], equals('JAIPUR'));
      for (final unexpectedKey in const [
        'org',
        'from',
        'origin',
        'pickup_point',
        'pickuppoint',
        'dest',
        'to',
        'destination',
        'deliveryat',
        'delivery_point',
        'deliverypoint',
        'Vehicle No',
      ]) {
        expect(restoredCloud.record.containsKey(unexpectedKey), isFalse, reason: 'Unexpected legacy key $unexpectedKey');
      }

      await tester.pumpWidget(
        MaterialApp(
          key: const Key('reopened_loc_veh_app'),
          home: EditBiltyScreen(
            key: const Key('reopened_loc_veh_edit'),
            item: restoredCloud,
            controller: controller,
            initialTab: 0,
          ),
        ),
      );
      await tester.pumpAndSettle();
      expect(tester.widget<TextField>(find.byKey(const Key('field_orgrefcode'))).controller?.text, equals('JAIPUR'));
      expect(tester.widget<TextField>(find.byKey(const Key('field_PickupPoint'))).controller?.text, equals('JAIPUR'));
      expect(borderColorFor('orgrefcode'), isNot(equals(const Color(0xFF10B981))));
      expect(borderColorFor('PickupPoint'), isNot(equals(const Color(0xFF10B981))));
      expect(borderColorFor('Vehicle No *'), equals(const Color(0xFF10B981)));

      // Excel 58-column export check (including state-code suffix removal only in Excel)
      final suffixItem = restoredCloud.copyWith(
        record: {
          ...restoredCloud.record,
          'orgrefcode': 'NEEMRANA-(RJ)',
          'Origen': 'NEEMRANA-(RJ)',
          'destrefcode': 'RAJPURA - (PB)',
          'Destination': 'RAJPURA - (PB)',
          'PickupPoint': 'NEEMRANA-(RJ)',
          'DeliveryPoint': 'RAJPURA - (PB)',
        },
      );
      final legacyStaleAliasItem = restoredCloud.copyWith(
        record: {
          ...restoredCloud.record,
          'orgrefcode': 'NEEMRANA-(RJ)',
          'Origen': 'STALE_ORG',
          'from': 'STALE_FROM',
          'destrefcode': 'RAJPURA - (PB)',
          'Destination': 'STALE_DEST',
          'to': 'STALE_TO',
          'PickupPoint': 'NEEMRANA-(RJ)',
          'pickup_point': 'STALE_PICKUP_SNAKE',
          'pickuppoint': 'STALE_PICKUP_LOWER',
          'DeliveryPoint': 'RAJPURA - (PB)',
          'delivery_point': 'STALE_DELIV_SNAKE',
          'Vehicle No *': 'NL01AF1465',
          'Vehicle No': 'STALE_VEH',
        },
      );
      final xlBytes = ExcelService().generateExcelBytes(
        items: [restoredCloud, suffixItem, legacyStaleAliasItem],
        schema: DocumentSchema.grBnf,
      );
      final decoded = xl.Excel.decodeBytes(xlBytes);
      final sheet = decoded.sheets['Sheet1']!;
      expect(sheet.maxColumns, equals(58));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 4, rowIndex: 1)).value?.toString(), equals('Global Marketing'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 8, rowIndex: 1)).value?.toString(), equals('JAIPUR'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 9, rowIndex: 1)).value?.toString(), equals('Rajpura'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 10, rowIndex: 1)).value?.toString(), equals('JAIPUR'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 11, rowIndex: 1)).value?.toString(), equals('Rajpura'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 20, rowIndex: 1)).value?.toString(), equals('NL01AF1465'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 8, rowIndex: 2)).value?.toString(), equals('NEEMRANA'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 9, rowIndex: 2)).value?.toString(), equals('RAJPURA'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 10, rowIndex: 2)).value?.toString(), equals('NEEMRANA'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 11, rowIndex: 2)).value?.toString(), equals('RAJPURA'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 8, rowIndex: 3)).value?.toString(), equals('NEEMRANA'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 9, rowIndex: 3)).value?.toString(), equals('RAJPURA'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 10, rowIndex: 3)).value?.toString(), equals('NEEMRANA'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 11, rowIndex: 3)).value?.toString(), equals('RAJPURA'));
      expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 20, rowIndex: 3)).value?.toString(), equals('NL01AF1465'));
      expect(suffixItem.record['orgrefcode'], equals('NEEMRANA-(RJ)'));
    });

    testWidgets(
      'Conflicting multi-EWB retry restores OCR values, clears green borders, protects manual edits, survives save/reopen, and exports Excel',
      (tester) async {
        SharedPreferences.setMockInitialValues({});
        final scripted = _ScriptedEwbGeminiService([
          // Call 1: Failed retry alone must NOT trigger a conflict
          {
            'success': true,
            'data': <String, String>{},
            'ewaybill_enrichment': {
              'status': 'server_error',
              'message': 'E-Way Bill server error',
              'ewaybill_no': '142564716299',
              'ewaybill_items': [
                {
                  'index': 1,
                  'ewaybill_no': '142564716299',
                  'status': 'server_error',
                  'message': 'E-Way Bill server error',
                  'updated_fields': <String>[],
                  'api_field_values': <String, String>{},
                }
              ],
            },
          },
          // Call 2 (after Save & Reopen): Matching values keep API values and green borders
          {
            'success': true,
            'data': <String, String>{
              'orgrefcode': 'Neemrana',
              'destrefcode': 'Rajpura',
              'PickupPoint': 'Neemrana',
              'DeliveryPoint': 'Rajpura',
              'Vehicle No *': 'NL01AF1465',
              'invoiceno': '12608I26-001645',
              'invoiedt': '28-09-2026',
              'Valid Upto': '10-12-2026',
              'valgoods': '5000',
            },
            'ewaybill_enrichment': {
              'status': 'success',
              'ewaybill_no': '142564716299',
              'updated_fields': [
                'orgrefcode',
                'destrefcode',
                'PickupPoint',
                'DeliveryPoint',
                'Vehicle No *',
                'invoiceno',
                'invoiedt',
                'Valid Upto',
                'valgoods',
              ],
              'api_field_values': {
                'orgrefcode': 'Neemrana',
                'destrefcode': 'Rajpura',
                'PickupPoint': 'Neemrana',
                'DeliveryPoint': 'Rajpura',
                'Vehicle No *': 'NL01AF1465',
              },
              'ewaybill_items': [
                {
                  'index': 1,
                  'ewaybill_no': '142564716299',
                  'invoice_no': '12608I26-001645',
                  'invoice_date': '28-09-2026',
                  'valid_upto': '10-12-2026',
                  'invoice_value': '5000',
                  'status': 'success',
                  'updated_fields': ['invoice_no', 'invoice_date', 'valid_upto', 'invoice_value'],
                  'api_field_values': {
                    'ewaybill_no': '142564716299',
                    'orgrefcode': 'Neemrana',
                    'destrefcode': 'Rajpura',
                    'PickupPoint': 'Neemrana',
                    'DeliveryPoint': 'Rajpura',
                    'Vehicle No *': 'NL01AF1465',
                  },
                }
              ],
            },
          },
          // Call 3 (after Save & Reopen of partial item + manual PickupPoint edit):
          // Conflicting orgrefcode/Vehicle vs agreeing destrefcode/DeliveryPoint
          {
            'success': true,
            'data': <String, String>{
              'orgrefcode': 'Tada',
              'destrefcode': 'Rajpura',
              'PickupPoint': 'Tada',
              'DeliveryPoint': 'Rajpura',
              'Vehicle No *': 'RJ32GE4379',
              'invoiceno': '12608I26-001645',
              'invoiedt': '28-09-2026',
              'Valid Upto': '10-12-2026',
              'valgoods': '5000',
            },
            'ewaybill_enrichment': {
              'status': 'success',
              'ewaybill_no': '142564716299',
              'updated_fields': [
                'orgrefcode',
                'destrefcode',
                'PickupPoint',
                'DeliveryPoint',
                'Vehicle No *',
                'invoiceno',
                'invoiedt',
                'Valid Upto',
                'valgoods',
              ],
              'api_field_values': {
                'orgrefcode': 'Tada',
                'destrefcode': 'Rajpura',
                'PickupPoint': 'Tada',
                'DeliveryPoint': 'Rajpura',
                'Vehicle No *': 'RJ32GE4379',
              },
              'ewaybill_items': [
                {
                  'index': 1,
                  'ewaybill_no': '142564716299',
                  'invoice_no': '12608I26-001645',
                  'invoice_date': '28-09-2026',
                  'valid_upto': '10-12-2026',
                  'invoice_value': '5000',
                  'status': 'success',
                  'updated_fields': ['invoice_no', 'invoice_date', 'valid_upto', 'invoice_value'],
                  'api_field_values': {
                    'ewaybill_no': '142564716299',
                    'orgrefcode': 'Tada',
                    'destrefcode': 'Rajpura',
                    'PickupPoint': 'Tada',
                    'DeliveryPoint': 'Rajpura',
                    'Vehicle No *': 'RJ32GE4379',
                  },
                }
              ],
            },
          },
          // Call 4: After manual edit on non-green field ('orgrefcode'), re-fetching row 2 NEVER overwrites manual edit
          {
            'success': true,
            'data': <String, String>{
              'orgrefcode': 'MUMBAI_API',
              'destrefcode': 'Rajpura',
              'PickupPoint': 'MUMBAI_API',
              'DeliveryPoint': 'Rajpura',
              'Vehicle No *': 'RJ32GE4379',
              'invoiceno': '12608I26-001645',
              'invoiedt': '28-09-2026',
              'Valid Upto': '10-12-2026',
              'valgoods': '5000',
            },
            'ewaybill_enrichment': {
              'status': 'success',
              'ewaybill_no': '142564716299',
              'updated_fields': [
                'orgrefcode',
                'destrefcode',
                'PickupPoint',
                'DeliveryPoint',
                'Vehicle No *',
              ],
              'api_field_values': {
                'orgrefcode': 'MUMBAI_API',
                'destrefcode': 'Rajpura',
                'PickupPoint': 'MUMBAI_API',
                'DeliveryPoint': 'Rajpura',
                'Vehicle No *': 'RJ32GE4379',
              },
              'ewaybill_items': [
                {
                  'index': 1,
                  'ewaybill_no': '142564716299',
                  'invoice_no': '12608I26-001645',
                  'invoice_date': '28-09-2026',
                  'valid_upto': '10-12-2026',
                  'invoice_value': '5000',
                  'status': 'success',
                  'updated_fields': ['invoice_no', 'invoice_date', 'valid_upto', 'invoice_value'],
                  'api_field_values': {
                    'ewaybill_no': '142564716299',
                    'orgrefcode': 'MUMBAI_API',
                    'destrefcode': 'Rajpura',
                    'PickupPoint': 'MUMBAI_API',
                    'DeliveryPoint': 'Rajpura',
                    'Vehicle No *': 'RJ32GE4379',
                  },
                }
              ],
            },
          },
        ]);
        final controller = BatchProcessingController(
          ocrService: _StubOcrService(),
          geminiService: scripted,
        );
        addTearDown(controller.dispose);

        final partialItem = BatchItem(
          id: 'multi-conflict-1',
          fileName: 'conflict.pdf',
          imagePath: '/tmp/conflict.pdf',
          status: BatchItemStatus.completed,
          createdAt: DateTime(2026, 9, 28),
          record: {
            'grno (*)': '5010',
            'grdt *': '28-09-2026',
            'Customer Name *': 'Global Marketing',
            'orgrefcode': 'Neemrana',
            'Origen': 'Neemrana',
            'destrefcode': 'Rajpura',
            'Destination': 'Rajpura',
            'PickupPoint': 'Neemrana',
            'DeliveryPoint': 'Rajpura',
            'Vehicle No *': 'NL01AF1465',
            'vehno': 'NL01AF1465',
            'Vehicle Type *': '32 FT Open',
            'cngr *': 'Unicharm India Pvt Ltd.',
            'cngrgstno *': '08AABCU0113A1Z7',
            'cnge *': 'GLOBAL MARKETING-PUNJAB TT',
            'cngegstno *': '03AJYPK4522G1Z5',
            'ewaybillno': '102564716297, 142564716299',
            'ewaybilldt': '28-09-2026',
            'invoiceno': 'INV-1',
            'invoiedt': '28-09-2026',
            'Valid Upto': '10-12-2026',
            'valgoods': '10000',
            'freight  *': '1200',
          },
          ewaybillEnrichment: {
            'status': 'partial_success',
            'message': '1 of 2 E-Way Bills updated (1 failed)',
            'ewaybill_no': '102564716297, 142564716299',
            'updated_fields': [
              'orgrefcode',
              'destrefcode',
              'PickupPoint',
              'DeliveryPoint',
              'Vehicle No *',
            ],
            'api_field_values': {
              'orgrefcode': 'Neemrana',
              'destrefcode': 'Rajpura',
              'PickupPoint': 'Neemrana',
              'DeliveryPoint': 'Rajpura',
              'Vehicle No *': 'NL01AF1465',
            },
            'ocr_field_values': {
              'orgrefcode': 'OCR_ORIGIN',
              'destrefcode': 'OCR_DEST',
              'PickupPoint': 'OCR_PICKUP',
              'DeliveryPoint': 'OCR_DELIV',
              'Vehicle No *': 'OCR_VEH',
            },
            'ewaybill_items': [
              {
                'index': 1,
                'ewaybill_no': '102564716297',
                'invoice_no': 'INV-1',
                'invoice_date': '28-09-2026',
                'valid_upto': '10-12-2026',
                'invoice_value': '10000',
                'status': 'success',
                'updated_fields': ['invoice_no', 'invoice_date', 'valid_upto', 'invoice_value'],
                'api_field_values': {
                  'ewaybill_no': '102564716297',
                  'orgrefcode': 'Neemrana',
                  'destrefcode': 'Rajpura',
                  'PickupPoint': 'Neemrana',
                  'DeliveryPoint': 'Rajpura',
                  'Vehicle No *': 'NL01AF1465',
                },
              },
              {
                'index': 2,
                'ewaybill_no': '142564716299',
                'invoice_no': '',
                'invoice_date': '',
                'valid_upto': '',
                'invoice_value': '',
                'status': 'not_found',
                'message': 'E-Way Bill not found',
                'updated_fields': <String>[],
                'api_field_values': <String, String>{},
                'expanded': true,
              },
            ],
          },
        );
        controller.addItemDirectly(partialItem);

        // Step A: Open Tab 4 -> Retry Row 2 with server_error -> NO conflict triggered
        await tester.pumpWidget(
          MaterialApp(home: EditBiltyScreen(item: partialItem, controller: controller, initialTab: 3)),
        );
        await tester.pumpAndSettle();

        await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_1_fetch_btn'))), alignment: 0.5);
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const Key('ewb_row_1_fetch_btn')));
        await tester.pumpAndSettle();
        expect(scripted.recordedRequests.first['ocr_field_values']['orgrefcode'], equals('OCR_ORIGIN'));

        await tester.tap(find.text('Basic Details'));
        await tester.pumpAndSettle();
        Color? borderColorFor(String key) {
          final tf = tester.widget<TextField>(find.byKey(Key('field_$key')));
          return tf.decoration?.enabledBorder?.borderSide.color;
        }
        expect(tester.widget<TextField>(find.byKey(const Key('field_orgrefcode'))).controller?.text, equals('Neemrana'));
        expect(borderColorFor('orgrefcode'), equals(const Color(0xFF10B981)));
        expect(borderColorFor('Vehicle No *'), equals(const Color(0xFF10B981)));

        // Step B: Save & Reopen (Local + Cloud JSON round-trip) -> preserves ocr_field_values
        await tester.tap(find.text('Next'));
        await tester.pumpAndSettle();
        final savedPartial = controller.items.firstWhere((i) => i.id == partialItem.id);
        final reopenedPartial = BatchItem.fromCloudDoc(
          BatchItem.fromLocalJson(savedPartial.toLocalJson()).toCloudDoc(),
        );
        expect(
          reopenedPartial.ewaybillEnrichment?['ocr_field_values']?['orgrefcode'],
          equals('OCR_ORIGIN'),
        );

        // Sub-check B1: Retry on a fresh copy with MATCHING API values -> keeps API values & green borders
        final matchingClone = BatchItem.fromCloudDoc(reopenedPartial.toCloudDoc());
        controller.addItemDirectly(matchingClone.copyWith(id: 'multi-match-clone'));
        final matchItem = controller.items.last;
        await tester.pumpWidget(
          MaterialApp(
            key: const Key('match_retry_app'),
            home: EditBiltyScreen(item: matchItem, controller: controller, initialTab: 3),
          ),
        );
        await tester.pumpAndSettle();
        await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_1_fetch_btn'))), alignment: 0.5);
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const Key('ewb_row_1_fetch_btn')));
        await tester.pumpAndSettle();
        await tester.tap(find.text('Basic Details'));
        await tester.pumpAndSettle();
        expect(tester.widget<TextField>(find.byKey(const Key('field_orgrefcode'))).controller?.text, equals('Neemrana'));
        expect(tester.widget<TextField>(find.byKey(const Key('field_Vehicle No *'))).controller?.text, equals('NL01AF1465'));
        expect(borderColorFor('orgrefcode'), equals(const Color(0xFF10B981)));
        expect(borderColorFor('Vehicle No *'), equals(const Color(0xFF10B981)));

        // Step C: On reopened partial item, manually edit PickupPoint first, then Retry Row 2 with CONFLICTING org/Vehicle & matching Dest
        await tester.pumpWidget(
          MaterialApp(
            key: const Key('conflict_reopen_app'),
            home: EditBiltyScreen(item: reopenedPartial, controller: controller, initialTab: 0),
          ),
        );
        await tester.pumpAndSettle();
        await tester.enterText(find.byKey(const Key('field_PickupPoint')), 'MANUAL_PICKUP');
        await tester.pumpAndSettle();
        expect(borderColorFor('PickupPoint'), isNot(equals(const Color(0xFF10B981))));

        await tester.tap(find.text('Other Details'));
        await tester.pumpAndSettle();
        await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_1_fetch_btn'))), alignment: 0.5);
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const Key('ewb_row_1_fetch_btn')));
        await tester.pumpAndSettle();

        await tester.tap(find.text('Basic Details'));
        await tester.pumpAndSettle();
        expect(tester.widget<TextField>(find.byKey(const Key('field_orgrefcode'))).controller?.text, equals('OCR_ORIGIN'));
        expect(tester.widget<TextField>(find.byKey(const Key('field_PickupPoint'))).controller?.text, equals('MANUAL_PICKUP'));
        expect(tester.widget<TextField>(find.byKey(const Key('field_destrefcode'))).controller?.text, equals('Rajpura'));
        expect(tester.widget<TextField>(find.byKey(const Key('field_DeliveryPoint'))).controller?.text, equals('Rajpura'));
        expect(tester.widget<TextField>(find.byKey(const Key('field_Vehicle No *'))).controller?.text, equals('OCR_VEH'));
        expect(borderColorFor('orgrefcode'), isNot(equals(const Color(0xFF10B981))));
        expect(borderColorFor('PickupPoint'), isNot(equals(const Color(0xFF10B981))));
        expect(borderColorFor('Vehicle No *'), isNot(equals(const Color(0xFF10B981))));
        expect(borderColorFor('destrefcode'), equals(const Color(0xFF10B981)));
        expect(borderColorFor('DeliveryPoint'), equals(const Color(0xFF10B981)));

        // Step D: Save, Reopen, and verify actual 58-column Excel export contains restored OCR / manual / agreed values
        await tester.tap(find.text('Next'));
        await tester.pumpAndSettle();
        final postConflictSaved = controller.items.firstWhere((i) => i.id == reopenedPartial.id);
        expect(postConflictSaved.record['Origen'], equals('OCR_ORIGIN'));
        expect(postConflictSaved.record['PickupPoint'], equals('MANUAL_PICKUP'));
        expect(postConflictSaved.record['vehno'], equals('OCR_VEH'));

        final postConflictReopened = BatchItem.fromCloudDoc(
          BatchItem.fromLocalJson(postConflictSaved.toLocalJson()).toCloudDoc(),
        );
        final xlBytes = ExcelService().generateExcelBytes(
          items: [postConflictReopened],
          schema: DocumentSchema.grBnf,
        );
        final decoded = xl.Excel.decodeBytes(xlBytes);
        final sheet = decoded.sheets['Sheet1']!;
        expect(sheet.maxColumns, equals(58));
        expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 8, rowIndex: 1)).value?.toString(), equals('OCR_ORIGIN'));
        expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 9, rowIndex: 1)).value?.toString(), equals('Rajpura'));
        expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 10, rowIndex: 1)).value?.toString(), equals('MANUAL_PICKUP'));
        expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 11, rowIndex: 1)).value?.toString(), equals('Rajpura'));
        expect(sheet.cell(xl.CellIndex.indexByColumnRow(columnIndex: 20, rowIndex: 1)).value?.toString(), equals('OCR_VEH'));

        // Step E: Manual edit on non-green field ('orgrefcode' after conflict) is NEVER overwritten by later row fetch
        await tester.pumpWidget(
          MaterialApp(
            key: const Key('post_conflict_manual_app'),
            home: EditBiltyScreen(item: postConflictReopened, controller: controller, initialTab: 0),
          ),
        );
        await tester.pumpAndSettle();
        await tester.enterText(find.byKey(const Key('field_orgrefcode')), 'POST_CONFLICT_MANUAL');
        await tester.pumpAndSettle();
        await tester.tap(find.text('Other Details'));
        await tester.pumpAndSettle();
        await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_1_ewb'))), alignment: 0.5);
        await tester.pumpAndSettle();
        await tester.enterText(find.byKey(const Key('ewb_row_1_ewb')), '142564716300');
        await tester.pumpAndSettle();
        if (find.byKey(const Key('ewb_row_1_fetch_btn')).evaluate().isEmpty) {
          await tester.tap(find.byKey(const Key('ewb_row_1_chevron')));
          await tester.pumpAndSettle();
        }
        await Scrollable.ensureVisible(tester.element(find.byKey(const Key('ewb_row_1_fetch_btn'))), alignment: 0.5);
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const Key('ewb_row_1_fetch_btn')));
        await tester.pumpAndSettle();
        await tester.tap(find.text('Basic Details'));
        await tester.pumpAndSettle();
        expect(tester.widget<TextField>(find.byKey(const Key('field_orgrefcode'))).controller?.text, equals('POST_CONFLICT_MANUAL'));
        expect(borderColorFor('orgrefcode'), isNot(equals(const Color(0xFF10B981))));
      },
    );
  });
}
