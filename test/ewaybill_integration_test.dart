import 'package:excel/excel.dart' as xl;
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:ocr_to_excel/config/document_schema.dart';
import 'package:ocr_to_excel/models/batch_item.dart';
import 'package:ocr_to_excel/models/extraction_result.dart';
import 'package:ocr_to_excel/services/excel_service.dart';
import 'package:ocr_to_excel/services/ocr_service.dart';
import 'package:ocr_to_excel/state/batch_controller.dart';
import 'package:ocr_to_excel/views/screens/edit_bilty_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _StubOcrService extends OcrService {
  @override
  Future<void> dispose() async {}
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
      await tester.enterText(find.byKey(const Key('field_ewaybillno')), '999999999999');
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.text('Basic Details'));
      await tester.tap(find.text('Basic Details'));
      await tester.pumpAndSettle();
      expect(borderColorForField(tester, 'ewaybilldt'), isNot(equals(const Color(0xFF10B981))));
      expect(find.text('E-Way Bill details require refresh'), findsOneWidget);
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
  });
}
