import 'package:excel/excel.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:ocr_to_excel/config/document_schema.dart';
import 'package:ocr_to_excel/models/batch_item.dart';
import 'package:ocr_to_excel/services/excel_service.dart';
import 'package:ocr_to_excel/services/ocr_service.dart';
import 'package:ocr_to_excel/state/batch_controller.dart';
import 'package:ocr_to_excel/views/screens/batch_queue_screen.dart';
import 'package:ocr_to_excel/views/screens/customization_driver_screen.dart';
import 'package:ocr_to_excel/views/screens/edit_bilty_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

class StubOcrService extends OcrService {
  @override
  Future<void> dispose() async {}
}

Map<String, String> _baseCompleteRecord([Map<String, String>? overrides]) {
  final rec = <String, String>{
    'grno (*)': 'LR-7001',
    'LR No *': 'LR-7001',
    'grdt *': '12-10-2026',
    'Customer Name *': 'HIMALAYA WELLNESS COMPANY',
    'Depatment Name': 'HIMALAYA-SILIGURI',
    'Counter': 'DELHI',
    'Vehicle No *': 'KA23B5235',
    'Vehicle Type *': 'Market',
    'Vehicle Category': 'Market',
    'cngr *': 'HIMALAYA WELLNESS COMPANY',
    'cngrgstno *': '27ABCDE1234F1Z5',
    'cnge *': 'APEX PHARMA',
    'cngegstno *': '29ABCDE1234F2Z6',
    'goods': 'Ayurvedic Medicine',
    'Driver Name *': 'RAMESH KUMAR',
    'Mobile no   *': '9876543210',
    'Liscense No *': 'KA23 20180001234',
    'Valid Up to *': '31-12-2030',
    'Loading Start date *': '12-10-2026',
    'LoadingTime': '10:30',
    'ShipmentNo': 'SHP-7001',
    'OrderNo': 'ORD-7001',
    'OrderDate': '11-10-2026',
    'freight  *': '1850',
    'Valid Upto': '20-10-2026',
  };
  if (overrides != null) {
    rec.addAll(overrides);
  }
  return rec;
}

TextField _findTextFieldByLabel(WidgetTester tester, String labelText) {
  final finder = find.byWidgetPredicate(
    (w) => w is TextField && w.decoration?.labelText == labelText,
  );
  expect(finder, findsOneWidget, reason: 'Expected TextField with label "$labelText"');
  return tester.widget<TextField>(finder);
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({
      'bnf_user_mobile': '8009970417',
      'bnf_user_name': 'Test User',
      'bnf_user_token': 'bnf_token',
    });
  });

  group('Req 1 & 3: Save & Verify Preserves Entered Values & Selective Highlights', () {
    testWidgets(
        'Validation failure highlights only empty fields and preserves entered data across modal, tab navigation, and AppBar Back',
        (tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());
      addTearDown(() => tester.view.resetDevicePixelRatio());

      final controller = BatchProcessingController(
        useGeminiBackend: false,
        ocrService: StubOcrService(),
      );
      addTearDown(controller.dispose);

      // Start with Description of Goods empty (Step 2 Tab 2) and Driver Mobile & Freight empty (Screen 4b)
      final item = BatchItem(
        id: 'preserve-test-1',
        fileName: 'preserve_1.jpg',
        imagePath: '/tmp/preserve_1.jpg',
        createdAt: DateTime.now(),
        record: _baseCompleteRecord({
          'goods': '',
          'freight  *': '',
          'freight': '',
          'Mobile no   *': '',
          'Driver Name *': '',
          'cngr *': 'ENTERED CONSIGNOR CO',
        }),
      );
      controller.addItemDirectly(item);

      await tester.pumpWidget(
        MaterialApp(
          home: EditBiltyScreen(
            item: item,
            controller: controller,
            initialTab: 2, // Cargo Details tab showing Description of Goods *
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Selective highlight on EditBiltyScreen Cargo Tab: Description of Goods * is red, Customer Name * (filled) or optional fields are NOT red
      final goodsTf = _findTextFieldByLabel(tester, 'Description of Goods *');
      expect(goodsTf.decoration?.labelStyle?.color, const Color(0xFFDC2626));

      // Switch to Tab 1 (Parties) and confirm empty optional Consignee GSTIN is NOT red
      await tester.tap(find.text('Consignor / Consignee'));
      await tester.pumpAndSettle();
      final emptyCngeItem = item.copyWith(
        record: Map<String, String>.from(item.record)..['cngegstno *'] = '',
      );
      await tester.pumpWidget(
        MaterialApp(
          home: EditBiltyScreen(
            item: emptyCngeItem,
            controller: controller,
            initialTab: 1,
          ),
        ),
      );
      await tester.pumpAndSettle();

      final cngrNameTf = _findTextFieldByLabel(tester, 'Consignor Name *');
      expect(cngrNameTf.decoration?.labelStyle?.color, isNot(const Color(0xFFDC2626)));

      // Clear Consignee GSTIN and confirm it is NOT red even though empty
      await tester.enterText(
        find.byWidgetPredicate((w) => w is TextField && w.decoration?.labelText == 'Consignee GSTIN'),
        '',
      );
      await tester.pumpAndSettle();
      final cngeGstTf = _findTextFieldByLabel(tester, 'Consignee GSTIN');
      expect(cngeGstTf.decoration?.labelStyle?.color, isNot(const Color(0xFFDC2626)));
      expect(cngeGstTf.decoration?.fillColor, isNot(const Color(0xFFFEF2F2)));

      // Navigate across tabs to Tab 3 and then Next: Master Data -> CustomizationDriverScreen
      await tester.tap(find.text('Other Details'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Next: Master Data'));
      await tester.pumpAndSettle();
      expect(find.text('LR Customization & Driver Details'), findsOneWidget);

      // Enter manual Freight Charge * and Driver Name *, leaving Driver Mobile No * empty
      final freightFinder = find.byKey(const Key('custom_freight_field'));
      await tester.ensureVisible(freightFinder);
      await tester.enterText(freightFinder, '2450');
      final driverNameFinder = find.byWidgetPredicate(
        (w) => w is TextField && w.decoration?.hintText == 'Driver Full Name',
      );
      await tester.ensureVisible(driverNameFinder);
      await tester.enterText(driverNameFinder, 'SURESH SINGH');
      await tester.pumpAndSettle();

      // Tap Save & Verify -> must fail because Description of Goods * and Driver Mobile No * are empty
      final saveBtn = find.text('Save & Verify');
      await tester.ensureVisible(saveBtn);
      await tester.tap(saveBtn);
      await tester.pumpAndSettle();

      expect(find.text('Mandatory Fields Incomplete'), findsOneWidget);
      expect(find.textContaining('Description of Goods *'), findsWidgets);
      expect(find.textContaining('Driver Mobile No *'), findsWidgets);

      // Values entered BEFORE validation failure MUST already be saved in controller
      final afterFailItem = controller.items.firstWhere((i) => i.id == 'preserve-test-1');
      expect(afterFailItem.record['freight  *'], '2450');
      expect(afterFailItem.record['Driver Name *'], 'SURESH SINGH');
      expect(afterFailItem.record['cngr *'], 'ENTERED CONSIGNOR CO');

      // Tap 'Fix Incomplete Field' -> navigates back across screens to EditBiltyScreen Tab 2 (Description of Goods *)
      await tester.tap(find.byKey(const Key('modal_fix_first_field_btn')));
      await tester.pumpAndSettle(const Duration(milliseconds: 500));

      expect(find.text('Verify & Edit LR'), findsOneWidget);
      // Fill Description of Goods * now
      final goodsInputAfterBack = find.byWidgetPredicate(
        (w) => w is TextField && w.decoration?.labelText == 'Description of Goods *',
      );
      expect(goodsInputAfterBack, findsOneWidget);
      // Enter manual goods text
      await tester.enterText(goodsInputAfterBack, 'MANUAL PHARMA GOODS');
      await tester.pumpAndSettle();

      // Navigate forward again to CustomizationDriverScreen and verify Freight + Driver Name were preserved!
      await tester.tap(find.text('Other Details'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Next: Master Data'));
      await tester.pumpAndSettle();
      expect(find.text('LR Customization & Driver Details'), findsOneWidget);
      expect(tester.widget<TextField>(freightFinder).controller?.text, '2450');
      expect(tester.widget<TextField>(driverNameFinder).controller?.text, 'SURESH SINGH');

      // Now edit Freight to 2600 and tap AppBar Back arrow -> must ALSO preserve 2600 + Driver Name + manual Goods!
      await tester.ensureVisible(freightFinder);
      await tester.enterText(freightFinder, '2600');
      await tester.pumpAndSettle();
      await tester.tap(find.byIcon(Icons.arrow_back).first);
      await tester.pumpAndSettle(const Duration(milliseconds: 500));

      expect(find.byType(EditBiltyScreen), findsOneWidget);
      final afterAppBarBackItem = controller.items.firstWhere((i) => i.id == 'preserve-test-1');
      expect(afterAppBarBackItem.record['freight  *'], '2600');
      expect(afterAppBarBackItem.record['Driver Name *'], 'SURESH SINGH');
      expect(afterAppBarBackItem.record['goods'], 'MANUAL PHARMA GOODS');
    });
  });

  group('Req 2 & 4: Consignee GSTIN Optional & Description of Goods Mandatory', () {
    test('BatchItem.mandatoryKeys excludes Consignee GSTIN and includes Description of Goods * and 5 confirmed mandatory fields', () {
      expect(BatchItem.mandatoryKeys.contains('cngegstno *'), isFalse);
      expect(BatchItem.mandatoryKeys.contains('goods'), isTrue);
      expect(BatchItem.mandatoryLabels['goods'], 'Description of Goods *');
      expect(BatchItem.mandatoryKeys.contains('ShipmentNo'), isTrue);
      expect(BatchItem.mandatoryKeys.contains('Loading Start date *'), isTrue);
      expect(BatchItem.mandatoryKeys.contains('LoadingTime'), isTrue);
      expect(BatchItem.mandatoryKeys.contains('OrderNo'), isTrue);
      expect(BatchItem.mandatoryKeys.contains('OrderDate'), isTrue);

      final verifiedWithoutCngeGst = BatchItem(
        id: 'opt-cnge-1',
        fileName: 'opt.jpg',
        imagePath: '/tmp/opt.jpg',
        status: BatchItemStatus.completed,
        createdAt: DateTime.now(),
        record: _baseCompleteRecord({'cngegstno *': ''}),
      );
      expect(verifiedWithoutCngeGst.isVerified, isTrue);

      final unverifiedWithoutGoods = BatchItem(
        id: 'req-goods-1',
        fileName: 'goods.jpg',
        imagePath: '/tmp/goods.jpg',
        status: BatchItemStatus.completed,
        createdAt: DateTime.now(),
        record: _baseCompleteRecord({'goods': ''}),
      );
      expect(unverifiedWithoutGoods.isVerified, isFalse);
    });

    testWidgets('EditBiltyScreen allows empty Consignee GSTIN but blocks malformed non-empty Consignee GSTIN', (tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());
      addTearDown(() => tester.view.resetDevicePixelRatio());

      final controller = BatchProcessingController(
        useGeminiBackend: false,
        ocrService: StubOcrService(),
      );
      addTearDown(controller.dispose);

      final item = BatchItem(
        id: 'cnge-gst-check',
        fileName: 'cnge.jpg',
        imagePath: '/tmp/cnge.jpg',
        createdAt: DateTime.now(),
        record: _baseCompleteRecord({'cngegstno *': ''}),
      );

      await tester.pumpWidget(
        MaterialApp(
          home: EditBiltyScreen(item: item, controller: controller, initialTab: 1),
        ),
      );
      await tester.pumpAndSettle();

      // Empty Consignee GSTIN -> tapping Next advances to Tab 2 without error
      await tester.tap(find.text('Next'));
      await tester.pumpAndSettle();
      expect(find.text('Cargo, Packaging & Seal Details'), findsOneWidget);

      // Go back to Tab 1 and enter invalid Consignee GSTIN -> Next blocks with format error
      await tester.tap(find.text('Consignor / Consignee'));
      await tester.pumpAndSettle();
      await tester.enterText(
        find.byWidgetPredicate((w) => w is TextField && w.decoration?.labelText == 'Consignee GSTIN'),
        'BADGST123',
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('Next'));
      await tester.pumpAndSettle();
      expect(find.textContaining('Invalid Consignee GST Number'), findsOneWidget);

      // Fix Consignee GSTIN to valid 15-char GST -> advances cleanly
      await tester.enterText(
        find.byWidgetPredicate((w) => w is TextField && w.decoration?.labelText == 'Consignee GSTIN'),
        '29AABCU9603R1ZM',
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('Next'));
      await tester.pumpAndSettle();
      expect(find.text('Cargo, Packaging & Seal Details'), findsOneWidget);
    });

    testWidgets('Full Save & Verify succeeds with empty Consignee GSTIN and manual Description of Goods *', (tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());
      addTearDown(() => tester.view.resetDevicePixelRatio());

      final controller = BatchProcessingController(
        useGeminiBackend: false,
        ocrService: StubOcrService(),
      );
      addTearDown(controller.dispose);

      final item = BatchItem(
        id: 'verify-no-cnge-gst',
        fileName: 'verify.jpg',
        imagePath: '/tmp/verify.jpg',
        createdAt: DateTime.now(),
        record: _baseCompleteRecord({
          'cngegstno *': '',
          'goods': 'CUSTOM CERAMIC TILES',
          '_goods_manual': 'true',
        }),
      );
      controller.addItemDirectly(item);

      await tester.pumpWidget(
        MaterialApp(
          home: CustomizationDriverScreen(item: item, controller: controller),
        ),
      );
      await tester.pumpAndSettle();

      await tester.tap(find.text('Save & Verify'));
      await tester.pumpAndSettle();

      expect(find.byType(BatchQueueScreen), findsOneWidget);
      final saved = controller.items.firstWhere((i) => i.id == 'verify-no-cnge-gst');
      expect(saved.isVerified, isTrue);
      expect(saved.record['cngegstno *'], '');
      expect(saved.record['goods'], 'CUSTOM CERAMIC TILES');
    });
  });

  group('Req 3 & 5: E-Way Bill Valid Upto Sanitization, DL Separation & 58-Col Excel Structure', () {
    test('BatchItem.sanitizeEwbValidUpto clears invalid dates and keeps valid dates', () {
      expect(BatchItem.sanitizeEwbValidUpto('20/10/2026'), '20-10-2026');
      expect(BatchItem.sanitizeEwbValidUpto('20-OCT-2026 11:59 PM'), '20-10-2026');
      expect(BatchItem.sanitizeEwbValidUpto('2026-10-20'), '20-10-2026');
      expect(BatchItem.sanitizeEwbValidUpto('31/02/2026'), '');
      expect(BatchItem.sanitizeEwbValidUpto('N/A'), '');
      expect(BatchItem.sanitizeEwbValidUpto('-'), '');
      expect(BatchItem.sanitizeEwbValidUpto('null'), '');
      expect(BatchItem.sanitizeEwbValidUpto(''), '');
    });

    test('BatchItem.resolveField & ExcelService export keep Driver Valid Up to * strictly isolated from EWB Valid Upto and preserve 58 columns with native DateTime & Time cells', () {
      // Item 1: Invalid EWB Valid Upto + valid Driver DL + valid LR Date
      final itemInvalidEwb = BatchItem(
        id: 'ewb-sep-1',
        fileName: 'sep1.jpg',
        imagePath: '/tmp/sep1.jpg',
        status: BatchItemStatus.completed,
        createdAt: DateTime.now(),
        record: _baseCompleteRecord({
          'Valid Upto': '31/02/2026', // invalid calendar date
          'valid_upto': '31-12-2030', // DL snake_case alias only
          'Valid Up to *': '31-12-2030',
          'grdt *': '12-10-2026',
          'cngegstno *': '',
          'goods': 'CUSTOM CERAMIC TILES',
          '_goods_manual': 'true',
          'is_verified': 'true',
        }),
      );

      expect(itemInvalidEwb.resolveField('Valid Upto'), '');
      expect(itemInvalidEwb.resolveField('Valid Up to *'), '31-12-2030');
      expect(itemInvalidEwb.resolveField('grdt *'), '12-10-2026');
      expect(itemInvalidEwb.resolveField('Transit Days'), '');

      // Item 2: Valid EWB Valid Upto + different Driver DL Valid Up to * + non-empty Consignee GSTIN
      final itemValidEwb = BatchItem(
        id: 'ewb-sep-2',
        fileName: 'sep2.jpg',
        imagePath: '/tmp/sep2.jpg',
        status: BatchItemStatus.completed,
        createdAt: DateTime.now(),
        record: _baseCompleteRecord({
          'grno (*)': 'LR-7002',
          'LR No *': 'LR-7002',
          'Valid Upto': '20/10/2026',
          'Valid Up to *': '31-12-2030',
          'grdt *': '12-10-2026',
          'cngegstno *': '29AABCU9603R1ZM',
          'goods': 'Surgical Dressings',
          '_goods_manual': 'true',
          'Reference': 'REF-7002',
          'ExpectedDeliveryDate': '25-10-2026',
          '_expected_delivery_manual': 'true',
          'LoadingTime': '14:45',
          'is_verified': 'true',
        }),
      );

      expect(itemValidEwb.resolveField('Valid Upto'), '20-10-2026');
      expect(itemValidEwb.resolveField('Valid Up to *'), '31-12-2030');
      expect(itemValidEwb.resolveField('Transit Days'), '8');

      final excelBytes = ExcelService().generateExcelBytes(
        items: [itemInvalidEwb, itemValidEwb],
        schema: DocumentSchema.grBnf,
      );
      final decoded = Excel.decodeBytes(excelBytes);
      final sheet = decoded.tables[decoded.tables.keys.first]!;

      final headers = sheet.rows.first.map((c) => c?.value?.toString() ?? '').toList();
      expect(headers.length, 58);
      expect(headers, equals(ExcelService.lrFormat58Headers));

      final ewbCol = headers.indexOf('ValidUpto');
      final dlCol = headers.indexOf('DrivingValidUpto');
      final transitCol = headers.indexOf('TransitDays');
      final goodsCol = headers.indexOf('Goods');
      final cngeGstCol = headers.indexOf('ConsigneeGST');
      final grdtCol = headers.indexOf('GrDate');
      final expDelivCol = headers.indexOf('ExpectedDeliveryDate');
      final refCol = headers.indexOf('Reference');
      final shipCol = headers.indexOf('ShipmentNo');
      final ordNoCol = headers.indexOf('OrderNo');
      final ordDtCol = headers.indexOf('OrderDate');
      final loadTmCol = headers.indexOf('LoadingTime');

      String cellStr(Data? cell) {
        final v = cell?.value;
        if (v == null) return '';
        if (v is DateCellValue) {
          return '${v.day.toString().padLeft(2, '0')}-${v.month.toString().padLeft(2, '0')}-${v.year}';
        }
        if (v is TimeCellValue) {
          return '${v.hour.toString().padLeft(2, '0')}:${v.minute.toString().padLeft(2, '0')}';
        }
        return v.toString();
      }

      final row1 = sheet.rows[1];
      final row2 = sheet.rows[2];

      expect(cellStr(row1[ewbCol]), '');
      expect(cellStr(row1[dlCol]), '31-12-2030');
      expect(cellStr(row1[transitCol]), '');
      expect(cellStr(row1[grdtCol]), '12-10-2026');
      expect(cellStr(row1[goodsCol]), 'CUSTOM CERAMIC TILES');
      expect(cellStr(row1[cngeGstCol]), '');

      expect(cellStr(row2[ewbCol]), '20-10-2026');
      expect(cellStr(row2[dlCol]), '31-12-2030');
      expect(cellStr(row2[transitCol]), '8');
      expect(cellStr(row2[goodsCol]), 'Surgical Dressings');
      expect(cellStr(row2[cngeGstCol]), '29AABCU9603R1ZM');
      expect(row2[expDelivCol]?.value, isA<DateCellValue>());
      expect(cellStr(row2[expDelivCol]), '25-10-2026');
      expect(row2[ordDtCol]?.value, isA<DateCellValue>());
      expect(cellStr(row2[ordDtCol]), '11-10-2026');
      expect(row2[loadTmCol]?.value, isA<TimeCellValue>());
      expect(cellStr(row2[loadTmCol]), '14:45');
      expect(cellStr(row2[refCol]), 'REF-7002');
      expect(cellStr(row2[shipCol]), 'SHP-7001');
      expect(cellStr(row2[ordNoCol]), 'ORD-7001');
    });

    testWidgets('EditBiltyScreen keeps E-Way Bill Valid Upto empty when only Driver DL Valid Up to * is populated',
        (tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());
      addTearDown(() => tester.view.resetDevicePixelRatio());

      final controller = BatchProcessingController(
        useGeminiBackend: false,
        ocrService: StubOcrService(),
      );
      addTearDown(controller.dispose);

      final item = BatchItem(
        id: 'ui-sep-1',
        fileName: 'ui_sep.jpg',
        imagePath: '/tmp/ui_sep.jpg',
        createdAt: DateTime.now(),
        record: _baseCompleteRecord({
          'Valid Upto': 'N/A',
          'valid_upto': '31-12-2030',
          'Valid Up to *': '31-12-2030',
        }),
      );

      await tester.pumpWidget(
        MaterialApp(
          home: EditBiltyScreen(item: item, controller: controller, initialTab: 3),
        ),
      );
      await tester.pumpAndSettle();

      final ewbTf = _findTextFieldByLabel(tester, 'E-Way Bill Valid Upto');
      expect(ewbTf.controller?.text, '');
    });

    testWidgets(
      'Missing ShipmentNo/OrderNo/LoadingTime blocks Save & Verify without clearing entered optional values',
      (tester) async {
        tester.view.physicalSize = const Size(1080, 2400);
        tester.view.devicePixelRatio = 1.0;
        addTearDown(() => tester.view.resetPhysicalSize());
        addTearDown(() => tester.view.resetDevicePixelRatio());

        final controller = BatchProcessingController(
          useGeminiBackend: false,
          ocrService: StubOcrService(),
        );
        addTearDown(controller.dispose);

        final incompleteItem = BatchItem(
          id: 'missing-new-mandatory-1',
          fileName: 'incomplete_new.jpg',
          imagePath: '/tmp/incomplete_new.jpg',
          createdAt: DateTime.now(),
          record: _baseCompleteRecord({
            'ShipmentNo': '',
            'LoadingTime': '',
            'OrderNo': '',
            'OrderDate': '',
            'Reference': 'KEEP-MY-REF',
            'ExpectedDeliveryDate': '22-10-2026',
            '_expected_delivery_manual': 'true',
          }),
        );
        controller.addItemDirectly(incompleteItem);

        await tester.pumpWidget(
          MaterialApp(
            home: CustomizationDriverScreen(item: incompleteItem, controller: controller),
          ),
        );
        await tester.pumpAndSettle();

        final saveBtn = find.text('Save & Verify');
        await tester.ensureVisible(saveBtn);
        await tester.tap(saveBtn);
        await tester.pumpAndSettle();

        expect(find.text('Mandatory Fields Incomplete'), findsOneWidget);
        expect(find.textContaining('Shipment No *'), findsWidgets);
        expect(find.textContaining('Loading Time *'), findsWidgets);
        expect(find.textContaining('Order No *'), findsWidgets);
        expect(find.textContaining('Order Date *'), findsWidgets);

        final preserved = controller.items.firstWhere((i) => i.id == 'missing-new-mandatory-1');
        expect(preserved.record['Reference'], 'KEEP-MY-REF');
        expect(preserved.record['ExpectedDeliveryDate'], '22-10-2026');
        expect(preserved.record['_expected_delivery_manual'], 'true');
        expect(preserved.record['freight  *'], '1850');
      },
    );
  });
}
