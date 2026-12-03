import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:ocr_to_excel/models/batch_item.dart';
import 'package:ocr_to_excel/services/format_parser.dart';
import 'package:ocr_to_excel/services/image_service.dart';
import 'package:ocr_to_excel/services/master_data_service.dart';
import 'package:ocr_to_excel/services/ocr_service.dart';
import 'package:ocr_to_excel/services/permission_service.dart';
import 'package:ocr_to_excel/state/batch_controller.dart';
import 'package:ocr_to_excel/views/screens/customization_driver_screen.dart';
import 'package:ocr_to_excel/views/screens/edit_bilty_screen.dart';

class _StubPermissionService extends PermissionService {}

class _StubImageService extends ImageService {}

class _StubOcrService extends OcrService {
  @override
  Future<void> dispose() async {}
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({
      'bnf_user_mobile': '9876543210',
      'bnf_user_name': 'Dropdown Tester',
    });
    MasterDataService.instance.setVehicleTypesForTesting([
      '32 FT Open',
      '20 FT Open',
      'TAURUS',
      '14 FT Open',
    ]);
    MasterDataService.instance.setGoodsListForTesting([
      'AUTO PARTS',
      'AYURVEDIC MEDICINES',
      'BABY DIAPERS',
    ]);
  });

  testWidgets(
    'EditBiltyScreen master dropdowns filter live as user types directly without clicking search button',
    (tester) async {
      tester.view.physicalSize = const Size(1080, 2200);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());

      final ctrl = BatchProcessingController(
        permissionService: _StubPermissionService(),
        imageService: _StubImageService(),
        ocrService: _StubOcrService(),
        parserService: FormatParserService(),
      );
      addTearDown(ctrl.dispose);

      final item = BatchItem(
        id: 'inline-edit-1',
        fileName: 'lr.jpg',
        imagePath: '/tmp/lr.jpg',
        status: BatchItemStatus.completed,
        createdAt: DateTime.now(),
        record: {
          'grno (*)': '12345',
          'grdt *': '24-11-2026',
          'Customer Name *': '',
          'Vehicle No *': 'MH12AB1234',
          'Vehicle Type *': '',
          'goods': '',
        },
      );
      ctrl.addItemDirectly(item);

      await tester.pumpWidget(
        MaterialApp(
          home: EditBiltyScreen(item: item, controller: ctrl, initialTab: 0),
        ),
      );
      await tester.pumpAndSettle();

      // 1. Direct typing in Customer Name * shows matching ManiFest customer instantly
      final custField = find.byKey(const Key('field_Customer Name *'));
      await tester.tap(custField);
      await tester.pumpAndSettle();
      await tester.enterText(custField, 'HIMALAYA');
      await tester.pumpAndSettle();

      expect(find.text('HIMALAYA WELLNESS COMPANY'), findsOneWidget);
      await tester.tap(find.text('HIMALAYA WELLNESS COMPANY'));
      await tester.pumpAndSettle();
      expect(
        tester.widget<TextField>(custField).controller?.text,
        'HIMALAYA WELLNESS COMPANY',
      );

      // Verify GST auto-lookup fired on option selection
      await tester.tap(find.text('Consignor / Consignee'));
      await tester.pumpAndSettle();
      final cngrGst = find.byWidgetPredicate(
        (w) => w is TextField && w.decoration?.labelText == 'Consignor GSTIN *',
      );
      expect(tester.widget<TextField>(cngrGst).controller?.text, '29AADFT3025B2ZK');

      // 2. Direct typing in Vehicle Type * filters live without clicking picker button
      await tester.tap(find.text('Basic Details'));
      await tester.pumpAndSettle();
      final vehField = find.byKey(const Key('field_Vehicle Type *'));
      await tester.ensureVisible(vehField);
      await tester.tap(vehField);
      await tester.pumpAndSettle();
      await tester.enterText(vehField, 'TAU');
      await tester.pumpAndSettle();

      expect(find.text('TAURUS'), findsOneWidget);
      expect(find.text('32 FT Open'), findsNothing);
      await tester.tap(find.text('TAURUS'));
      await tester.pumpAndSettle();
      expect(tester.widget<TextField>(vehField).controller?.text, 'TAURUS');

      // 3. Direct typing in Goods filters live without clicking picker button
      await tester.tap(find.text('Cargo Details'));
      await tester.pumpAndSettle();
      final goodsField = find.byKey(const Key('field_goods'));
      await tester.tap(goodsField);
      await tester.pumpAndSettle();
      await tester.enterText(goodsField, 'AYU');
      await tester.pumpAndSettle();

      expect(find.text('AYURVEDIC MEDICINES'), findsOneWidget);
      expect(find.text('AUTO PARTS'), findsNothing);
      await tester.tap(find.text('AYURVEDIC MEDICINES'));
      await tester.pumpAndSettle();
      expect(
        tester.widget<TextField>(goodsField).controller?.text,
        'AYURVEDIC MEDICINES',
      );
    },
  );

  testWidgets(
    'CustomizationDriverScreen Customer, Department, Counter & Product Type support direct typing live search',
    (tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());

      final ctrl = BatchProcessingController(
        permissionService: _StubPermissionService(),
        imageService: _StubImageService(),
        ocrService: _StubOcrService(),
        parserService: FormatParserService(),
      );
      addTearDown(ctrl.dispose);

      final item = BatchItem(
        id: 'inline-custom-1',
        fileName: 'lr.jpg',
        imagePath: '/tmp/lr.jpg',
        status: BatchItemStatus.completed,
        createdAt: DateTime.now(),
        record: {
          'grno (*)': '55667',
          'grdt *': '24-11-2026',
          'Customer Name *': '',
          'Depatment Name': '',
          'Counter': '',
          'Vehicle No *': 'KA23B5235',
          'Vehicle Type *': '32 FT Open',
          'cngr *': 'HIMALAYA WELLNESS COMPANY',
          'cngrgstno *': '29AADFT3025B2ZK',
          'cnge *': 'DEST PHARMA',
          'cngegstno *': '29BBBBB1111B2Z9',
          'Driver Name *': 'RAMESH',
          'Mobile no   *': '9876543210',
          'Liscense No *': 'MH12 20200001234',
          'Valid Up to *': '31-12-2030',
          'Loading Start date *': '24-11-2026',
          'LoadingTime': '09:30',
          'ShipmentNo': 'SHP-55667',
          'OrderNo': 'ORD-55667',
          'OrderDate': '23-11-2026',
          'freight  *': '5000',
        },
      );
      ctrl.addItemDirectly(item);

      await tester.pumpWidget(
        MaterialApp(
          home: CustomizationDriverScreen(item: item, controller: ctrl),
        ),
      );
      await tester.pumpAndSettle();

      // 1. Customer direct type & select
      final custField = find.byKey(const Key('custom_customer_field'));
      await tester.tap(custField);
      await tester.pumpAndSettle();
      await tester.enterText(custField, 'HIMALAYA');
      await tester.pumpAndSettle();
      expect(find.text('HIMALAYA WELLNESS COMPANY'), findsOneWidget);
      await tester.tap(find.text('HIMALAYA WELLNESS COMPANY'));
      await tester.pumpAndSettle();
      expect(
        tester.widget<TextField>(custField).controller?.text,
        'HIMALAYA WELLNESS COMPANY',
      );

      // 2. Department direct type & select (no modal sheet)
      final deptField = find.byKey(const Key('custom_department_field'));
      await tester.tap(deptField);
      await tester.pumpAndSettle();
      await tester.enterText(deptField, 'SILIGURI');
      await tester.pumpAndSettle();
      expect(find.text('HIMALAYA-SILIGURI'), findsOneWidget);
      await tester.tap(find.text('HIMALAYA-SILIGURI'));
      await tester.pumpAndSettle();
      expect(
        tester.widget<TextField>(deptField).controller?.text,
        'HIMALAYA-SILIGURI',
      );

      // 3. Counter direct type & select (no modal sheet)
      final counterField = find.byKey(const Key('custom_counter_field'));
      await tester.tap(counterField);
      await tester.pumpAndSettle();
      await tester.enterText(counterField, 'MUM');
      await tester.pumpAndSettle();
      expect(find.text('MUMBAI 01'), findsOneWidget);
      await tester.tap(find.text('MUMBAI 01'));
      await tester.pumpAndSettle();
      expect(
        tester.widget<TextField>(counterField).controller?.text,
        'MUMBAI 01',
      );

      // 4. Product Type direct type & select (no modal sheet)
      final prodField = find.byKey(const Key('custom_product_type_field'));
      await tester.ensureVisible(prodField);
      await tester.tap(prodField);
      await tester.pumpAndSettle();
      await tester.enterText(prodField, 'PTL');
      await tester.pumpAndSettle();
      expect(find.text('Surface-PTL'), findsOneWidget);
      await tester.tap(find.text('Surface-PTL'));
      await tester.pumpAndSettle();
      expect(
        tester.widget<TextField>(prodField).controller?.text,
        'Surface-PTL',
      );

      // Save & Verify resolves Branch and saves selected values
      final saveBtn = find.text('Save & Verify');
      await tester.ensureVisible(saveBtn);
      await tester.tap(saveBtn);
      await tester.pumpAndSettle();

      final saved = ctrl.items.first.record;
      expect(saved['Customer Name *'], 'HIMALAYA WELLNESS COMPANY');
      expect(saved['Depatment Name'], 'HIMALAYA-SILIGURI');
      expect(saved['Counter'], 'MUMBAI 01');
      expect(saved['Branch'], 'MUMBAI_1');
      expect(saved['Product Type'], 'Surface-PTL');
    },
  );
}
