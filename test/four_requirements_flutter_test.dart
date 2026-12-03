import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:ocr_to_excel/config/document_schema.dart';
import 'package:ocr_to_excel/models/batch_item.dart';
import 'package:ocr_to_excel/services/excel_service.dart';
import 'package:ocr_to_excel/services/master_data_service.dart';
import 'package:ocr_to_excel/state/batch_controller.dart';
import 'package:ocr_to_excel/views/screens/edit_bilty_screen.dart';

void main() {
  group('Requirement 1: Counter Name Mapping from Origin City', () {
    test('Matches exact Counter Name from BookingCounterMast.xlsx using Origin City', () {
      final master = MasterDataService.instance;
      expect(master.autoDetectCounter(originCity: 'Delhi'), equals('DELHI'));
      expect(master.autoDetectCounter(originCity: 'Bangalore'), equals('BANG-01'));
      expect(master.autoDetectCounter(originCity: 'Banglore'), equals('BANG-01'));
      expect(master.autoDetectCounter(originCity: 'Belgaum'), equals('BEL'));
      expect(master.autoDetectCounter(originCity: 'Belagavi'), equals('BEL'));
      expect(master.autoDetectCounter(originCity: 'Indore'), equals('INDORE-1'));
      expect(master.autoDetectCounter(originCity: 'Kolkata'), equals('KOL'));
      expect(master.autoDetectCounter(originCity: 'Calcutta'), equals('KOL'));
      expect(master.autoDetectCounter(originCity: 'Nagpur'), equals('1'));
      expect(master.autoDetectCounter(originCity: 'Raipur'), equals('RAIPUR-01'));
      expect(master.autoDetectCounter(originCity: 'Siliguri'), equals('SILIGURI-1'));
      expect(master.autoDetectCounter(originCity: 'Mumbai'), equals('MUMBAI 01'));
      expect(master.autoDetectCounter(originCity: 'Patiala'), equals('PATIALA'));
    });

    test('Leaves Counter Name empty when no reliable match is found (no hardcoded fallback)', () {
      final master = MasterDataService.instance;
      expect(master.autoDetectCounter(originCity: 'Pune'), equals(''));
      expect(master.autoDetectCounter(originCity: 'UnknownCity'), equals(''));
      expect(master.autoDetectCounter(originCity: ''), equals(''));
      expect(master.autoDetectCounter(originCity: null), equals(''));
    });
  });

  group('Requirement 2: Date Format DD-MM-YYYY', () {
    test('Strictly formats all dates into DD-MM-YYYY without converting or shifting values', () {
      expect(ExcelService.formatToDdMmYyyy('12/10/2026'), equals('12-10-2026'));
      expect(ExcelService.formatToDdMmYyyy('12-10-2026'), equals('12-10-2026'));
      expect(ExcelService.formatToDdMmYyyy('2026-10-12'), equals('12-10-2026'));
      expect(ExcelService.formatToDdMmYyyy('12-OCT-2026'), equals('12-10-2026'));
      expect(ExcelService.formatToDdMmYyyy('05 Oct 26'), equals('05-10-2026'));
      expect(ExcelService.formatToDdMmYyyy('01/04/2025'), equals('01-04-2025'));
      expect(ExcelService.formatToDdMmYyyy('12/10/2026 11:59:00 PM'), equals('12-10-2026'));
      expect(ExcelService.formatToDdMmYyyy('2026-10-12T15:30:00'), equals('12-10-2026'));
      expect(ExcelService.formatToDdMmYyyy(''), equals(''));
      expect(ExcelService.formatToDdMmYyyy(null), equals(''));
    });
  });

  group('Requirement 3: Department Mapping from Origin City', () {
    test('Matches exact Department from ManiFest.xlsx using Origin City and Customer', () {
      final master = MasterDataService.instance;
      const himalaya = 'HIMALAYA WELLNESS COMPANY';
      expect(master.autoDetectDepartment(originCity: 'Siliguri', customer: himalaya), equals('HIMALAYA-SILIGURI'));
      expect(master.autoDetectDepartment(originCity: 'Nagpur', customer: himalaya), equals('HIMALAYA-NAGPUR'));
      expect(master.autoDetectDepartment(originCity: 'Bangalore', customer: himalaya), equals('HIMALAYA-BANGLORE'));
      expect(master.autoDetectDepartment(originCity: 'Raipur', customer: himalaya), equals('HIMALAYA-RAIPUR'));
      expect(master.autoDetectDepartment(originCity: 'Delhi', customer: himalaya), equals('HIMALAYA-DELHI'));

      const goldPlus = 'GOLD PLUS FLOAT GLASS PRIVATE LIMITED';
      expect(master.autoDetectDepartment(originCity: 'Belgaum', customer: goldPlus), equals('GOLD PLUS-BELGUAM'));
      expect(master.autoDetectDepartment(originCity: 'Belguam', customer: goldPlus), equals('GOLD PLUS-BELGUAM'));

      const patanjali = 'PATANJALI PARIVAHAN PRIVATE LIMITED';
      expect(master.autoDetectDepartment(originCity: 'Hyderabad', customer: patanjali), equals('PATANJALI-HYDERABAD'));
      expect(master.autoDetectDepartment(originCity: 'Karanpura', customer: patanjali), equals('PATAN-KARANPURA'));
    });

    test('Leaves Department empty when no reliable match is found (no hardcoded fallback)', () {
      final master = MasterDataService.instance;
      const himalaya = 'HIMALAYA WELLNESS COMPANY';
      expect(master.autoDetectDepartment(originCity: 'Pune', customer: himalaya), equals(''));
      expect(master.autoDetectDepartment(originCity: 'Goa', customer: himalaya), equals(''));
      expect(master.autoDetectDepartment(originCity: '', customer: himalaya), equals(''));
      expect(master.autoDetectDepartment(originCity: null, customer: null), equals(''));
    });
  });

  group('Requirement 4: E-Way Bill Date Field in Basic Details', () {
    testWidgets('E-Way Bill Date field is rendered only in Basic Details tab', (WidgetTester tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());

      final controller = BatchProcessingController();
      final item = BatchItem(
        id: 'test_lr_eway',
        fileName: 'test.jpg',
        imagePath: '/tmp/test.jpg',
        createdAt: DateTime.now(),
        record: {
          'grno (*)': '12345',
          'grdt *': '12-10-2026',
          'Customer Name *': 'HIMALAYA WELLNESS COMPANY',
          'orgrefcode': 'DELHI',
          'destrefcode': 'MUMBAI',
          'Vehicle No *': 'MH12AB1234',
          'Vehicle Type *': 'Market',
          'freight  *': '5000',
          'ewaybilldt': '14-10-2026',
        },
      );
      controller.addItemDirectly(item);

      await tester.pumpWidget(
        MaterialApp(
          home: EditBiltyScreen(
            item: item,
            controller: controller,
            initialTab: 0, // Basic Details Tab
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Check E-Way Bill Date field label in Basic Details tab
      expect(find.text('E-Way Bill Date'), findsOneWidget);
      expect(find.text('14-10-2026'), findsOneWidget);
    });

    test('E-Way Bill Date, PickupPoint, DeliveryPoint and 6 new BA-BF columns form exact 58-column GTInfiniti Excel schema', () {
      // 58-column canonical headers (without duplicating LoadingStartDate or TransitDays)
      expect(ExcelService.lrFormat58Headers.length, equals(58));
      expect(ExcelService.lrFormat52Headers.length, equals(58));
      expect(ExcelService.lrFormat49Headers.length, equals(58));
      expect(ExcelService.lrFormat58Headers.where((h) => h == 'LoadingStartDate').length, equals(1));
      expect(ExcelService.lrFormat58Headers.where((h) => h == 'TransitDays').length, equals(1));
      expect(ExcelService.lrFormat58Headers.contains('PickupPoint'), isTrue);
      expect(ExcelService.lrFormat58Headers.contains('DeliveryPoint'), isTrue);
      expect(ExcelService.lrFormat58Headers.contains('EwayBillDate'), isTrue);
      expect(
        ExcelService.lrFormat58Headers.sublist(52),
        equals([
          'ExpectedDeliveryDate',
          'Reference',
          'ShipmentNo',
          'OrderNo',
          'OrderDate',
          'LoadingTime',
        ]),
      );

      // grBnf schema headers
      expect(DocumentSchema.grBnf.fields.length, equals(58));
      final grBnfKeys = DocumentSchema.grBnf.fields.map((f) => f.key).toList();
      expect(grBnfKeys.contains('PickupPoint'), isTrue);
      expect(grBnfKeys.contains('DeliveryPoint'), isTrue);
      expect(grBnfKeys.contains('EwayBillDate'), isTrue);
      expect(
        grBnfKeys.sublist(52),
        equals([
          'ExpectedDeliveryDate',
          'Reference',
          'ShipmentNo',
          'OrderNo',
          'OrderDate',
          'LoadingTime',
        ]),
      );
    });

    test('LoadingStartDate, TransitDays, ExpectedDeliveryDate auto-calc and manual override logic', () {
      // 1. GrDate fallback when LoadingStartDate not explicitly set, and blank when GrDate invalid
      final invalidDateItem = BatchItem(
        id: 'ld-invalid',
        fileName: 'a.jpg',
        imagePath: '/tmp/a.jpg',
        createdAt: DateTime.now(),
        record: {'grdt *': 'invalid-date'},
      );
      expect(invalidDateItem.resolveField('Loading Start date *'), equals(''));

      // 2. LoadingDate + TransitDays -> ExpectedDeliveryDate auto-calc
      final autoCalcItem = BatchItem(
        id: 'exp-auto',
        fileName: 'b.jpg',
        imagePath: '/tmp/b.jpg',
        createdAt: DateTime.now(),
        record: {
          'grdt *': '10-10-2026',
          'Loading Start date *': '12-10-2026',
          'Valid Upto': '19-10-2026', // GrDate -> ValidUpto = 9 days
        },
      );
      expect(autoCalcItem.resolveField('Transit Days'), equals('9'));
      expect(autoCalcItem.resolveField('ExpectedDeliveryDate'), equals('21-10-2026'));

      // 3. Fallback base date to GrDate when LoadingDate is manually cleared
      final baseFallbackItem = BatchItem(
        id: 'exp-base-grdt',
        fileName: 'c.jpg',
        imagePath: '/tmp/c.jpg',
        createdAt: DateTime.now(),
        record: {
          'grdt *': '10-10-2026',
          'Loading Start date *': '',
          '_loading_date_manual': 'true',
          'Transit Days': '5',
          '_transit_days_manual': 'true',
        },
      );
      expect(baseFallbackItem.resolveField('Loading Start date *'), equals(''));
      expect(baseFallbackItem.resolveField('ExpectedDeliveryDate'), equals('15-10-2026'));

      // 4. Manual ExpectedDeliveryDate override preserved and does NOT overwrite TransitDays
      final manualExpItem = BatchItem(
        id: 'exp-manual',
        fileName: 'd.jpg',
        imagePath: '/tmp/d.jpg',
        createdAt: DateTime.now(),
        record: {
          'grdt *': '10-10-2026',
          'Loading Start date *': '12-10-2026',
          'Transit Days': '6',
          '_transit_days_manual': 'true',
          'ExpectedDeliveryDate': '30-10-2026',
          '_expected_delivery_manual': 'true',
        },
      );
      expect(manualExpItem.resolveField('ExpectedDeliveryDate'), equals('30-10-2026'));
      expect(manualExpItem.resolveField('Transit Days'), equals('6'));
    });

    testWidgets('EditBiltyScreen displays ShipmentNo, Reference, paired Loading Date/Time and Order No/Date rows, and auto-calculating Expected Delivery Date', (tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());
      addTearDown(() => tester.view.resetDevicePixelRatio());

      final controller = BatchProcessingController(useGeminiBackend: false);
      addTearDown(controller.dispose);

      final item = BatchItem(
        id: 'ui-58-1',
        fileName: 'ui58.jpg',
        imagePath: '/tmp/ui58.jpg',
        createdAt: DateTime.now(),
        record: {
          'grno (*)': 'LR-5801',
          'grdt *': '10-10-2026',
          'Valid Upto': '14-10-2026',
          'ShipmentNo': 'SHP-5801',
          'Reference': 'REF-5801',
          'OrderNo': 'ORD-5801',
          'OrderDate': '09-10-2026',
          'Loading Start date *': '12-10-2026',
          'LoadingTime': '14:30',
        },
      );

      // Tab 0: Basic Details must NOT contain ShipmentNo
      await tester.pumpWidget(
        MaterialApp(home: EditBiltyScreen(item: item, controller: controller, initialTab: 0)),
      );
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('field_ShipmentNo')), findsNothing);

      // Switch to Tab 1: Consignor / Consignee -> Reference & Shipment No *
      await tester.tap(find.text('Consignor / Consignee'));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('field_Reference')), findsOneWidget);
      expect(find.byKey(const Key('field_ShipmentNo')), findsOneWidget);

      // Switch to Tab 2: Cargo Details -> Paired rows, pickers & optional Order No / Order Date labels (no *)
      await tester.tap(find.text('Cargo Details'));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('row_loading_date_time')), findsOneWidget);
      expect(find.byKey(const Key('row_order_no_date')), findsOneWidget);
      expect(find.byKey(const Key('date_picker_btn_Loading Start date *')), findsOneWidget);
      expect(find.byKey(const Key('time_picker_btn_LoadingTime')), findsOneWidget);
      expect(find.byKey(const Key('date_picker_btn_OrderDate')), findsOneWidget);
      expect(find.text('Order No'), findsOneWidget);
      expect(find.text('Order Date'), findsOneWidget);
      expect(find.text('Order No *'), findsNothing);
      expect(find.text('Order Date *'), findsNothing);

      // Switch to Tab 3: Other Details -> Expected Delivery Date & Transit Days auto-calc + manual override
      await tester.tap(find.text('Other Details'));
      await tester.pumpAndSettle();
      final expField = tester.widget<TextField>(find.byKey(const Key('field_ExpectedDeliveryDate')));
      final tdField = tester.widget<TextField>(find.byKey(const Key('field_Transit Days')));
      expect(tdField.controller?.text, equals('4'));
      expect(expField.controller?.text, equals('16-10-2026'));

      // Change Transit Days to 7 -> recalculates Expected Delivery Date
      await tester.enterText(find.byKey(const Key('field_Transit Days')), '7');
      await tester.pumpAndSettle();
      expect(expField.controller?.text, equals('19-10-2026'));

      // Manually edit Expected Delivery Date -> preserved without changing Transit Days
      await tester.enterText(find.byKey(const Key('field_ExpectedDeliveryDate')), '28-10-2026');
      await tester.pumpAndSettle();
      expect(tdField.controller?.text, equals('7'));

      // Subsequent Transit Days change must NOT overwrite manually edited Expected Delivery Date
      await tester.enterText(find.byKey(const Key('field_Transit Days')), '10');
      await tester.pumpAndSettle();
      expect(expField.controller?.text, equals('28-10-2026'));
    });
  });
}
