import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:ocr_to_excel/models/batch_item.dart';
import 'package:ocr_to_excel/services/master_data_service.dart';
import 'package:ocr_to_excel/services/ocr_service.dart';
import 'package:ocr_to_excel/state/batch_controller.dart';
import 'package:ocr_to_excel/views/screens/customization_driver_screen.dart';
import 'package:ocr_to_excel/views/screens/edit_bilty_screen.dart';

class _StubOcrService extends OcrService {
  @override
  Future<void> dispose() async {}
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  const expectedGlobalDepts = [
    'GLOBAL-BANGLORE',
    'GLOBAL MARKETING REYN-DELHI',
    'GLOBAL REYN-MH',
    'GLOBAL-PUNJAB',
    'GLOBAL-CHENNAI',
    'GLOBAL-DEL',
    'GLOBAL-MH',
  ];

  const expectedPatanjaliDepts = [
    'PATANJALI-HYDERABAD',
    'PATAN-KARANPURA',
    'PATAN-INDORE',
    'PATAN-JALNA',
    'PATAN-BHOPAL',
    'PATANJALI-INDORE',
    'PATANJALI-BHOPAL',
    'PATANJALI-JALNA',
    'PATANJALI-DEL',
  ];

  group('Customer Grouping & Strict Department Filtering (MasterDataService)', () {
    test('Consolidates Global and Patanjali into single canonical customers and preserves other customers', () {
      final master = MasterDataService.instance;
      final customers = master.getCustomers();

      expect(customers.length, 10);
      expect(customers, contains('GLOBAL MARKETING'));
      expect(customers, contains('PATANJALI PARIVAHAN PRIVATE LIMITED'));
      expect(customers, isNot(contains('GLOBAL MARKETING REYN')));
      expect(customers, isNot(contains('GLOBAL MARKETING ( DELHI )')));
      expect(customers, isNot(contains('GLOBAL MARKETING (PUNJAB)')));
      expect(customers, isNot(contains('PATANJALI PARIVAHAN PVT. LTD.-INDORE')));
      expect(customers, isNot(contains('PATANJALI PARIVAHAN – BHOPAL')));
      expect(customers, isNot(contains(' PATANJALI PARIVAHAN – JALNA')));

      // Global combined departments (exact)
      final globalDepts = master.getDepartmentDropdownOptions('GLOBAL MARKETING');
      expect(globalDepts.toSet(), equals(expectedGlobalDepts.toSet()));
      expect(globalDepts.length, expectedGlobalDepts.length);
      expect(master.getDepartmentDropdownOptions('Global Marketing').toSet(), equals(expectedGlobalDepts.toSet()));
      expect(master.getDepartmentDropdownOptions('GLOBAL MARKETING REYN').toSet(), equals(expectedGlobalDepts.toSet()));

      // Patanjali combined departments (exact)
      final patDepts = master.getDepartmentDropdownOptions('PATANJALI PARIVAHAN PRIVATE LIMITED');
      expect(patDepts.toSet(), equals(expectedPatanjaliDepts.toSet()));
      expect(patDepts.length, expectedPatanjaliDepts.length);
      expect(master.getDepartmentDropdownOptions('Patanjali Parivahan Private Limited').toSet(), equals(expectedPatanjaliDepts.toSet()));
      expect(master.getDepartmentDropdownOptions('PATANJALI PARIVAHAN PVT. LTD.-INDORE').toSet(), equals(expectedPatanjaliDepts.toSet()));

      // Individual customers keep exact mappings including spaces & punctuation
      expect(master.getDepartmentDropdownOptions('SHREE CIMENT'), equals(['SHREE CIMENT- MH']));
      expect(master.getDepartmentDropdownOptions('GOLD PLUS FLOAT GLASS PRIVATE LIMITED'), equals(['GOLD PLUS-BELGUAM']));
      expect(master.getDepartmentDropdownOptions('HIMALAYA WELLNESS COMPANY'), containsAll([
        'HIMALAYA-ZIRAKPUR ',
        'HIMALAYA - VIJAYAWADA',
        'HIM - TUMKUR',
        'HIMALAYA-DELHI',
      ]));

      // Empty or unmapped customer -> empty list (no cross-customer leakage)
      expect(master.getDepartmentDropdownOptions(''), isEmpty);
      expect(master.getDepartmentDropdownOptions('UNMAPPED CORP'), isEmpty);
    });

    test('Normalizes legacy unmerged SharedPreferences manifest cache automatically', () async {
      SharedPreferences.setMockInitialValues({
        'bnf_manifest_customer_departments_cache': jsonEncode({
          'GLOBAL MARKETING': ['GLOBAL-BANGLORE', 'GLOBAL-DEL'],
          'GLOBAL MARKETING REYN': ['GLOBAL MARKETING REYN-DELHI', 'GLOBAL REYN-MH'],
          'GLOBAL MARKETING ( DELHI )': ['GLOBAL-DEL'],
          'GLOBAL MARKETING (PUNJAB)': ['GLOBAL-PUNJAB'],
          'PATANJALI PARIVAHAN PRIVATE LIMITED': ['PATANJALI-HYDERABAD', 'PATAN-KARANPURA'],
          'PATANJALI PARIVAHAN PVT. LTD.-INDORE': ['PATANJALI-INDORE'],
          'PATANJALI PARIVAHAN \u2013 BHOPAL': ['PATANJALI-BHOPAL'],
          ' PATANJALI PARIVAHAN \u2013 JALNA': ['PATANJALI-JALNA'],
          'HIMALAYA WELLNESS COMPANY': ['HIMALAYA-DELHI', 'HIMALAYA-ZIRAKPUR '],
        }),
      });

      final normalized = MasterDataService.normalizeManifestMap({
        'GLOBAL MARKETING': ['GLOBAL-BANGLORE', 'GLOBAL-DEL'],
        'GLOBAL MARKETING REYN': ['GLOBAL MARKETING REYN-DELHI', 'GLOBAL REYN-MH'],
        'GLOBAL MARKETING ( DELHI )': ['GLOBAL-DEL'],
        'GLOBAL MARKETING (PUNJAB)': ['GLOBAL-PUNJAB'],
        'PATANJALI PARIVAHAN PRIVATE LIMITED': ['PATANJALI-HYDERABAD', 'PATAN-KARANPURA'],
        'PATANJALI PARIVAHAN PVT. LTD.-INDORE': ['PATANJALI-INDORE'],
        'PATANJALI PARIVAHAN \u2013 BHOPAL': ['PATANJALI-BHOPAL'],
        ' PATANJALI PARIVAHAN \u2013 JALNA': ['PATANJALI-JALNA'],
        'HIMALAYA WELLNESS COMPANY': ['HIMALAYA-DELHI', 'HIMALAYA-ZIRAKPUR '],
      });

      expect(normalized.keys.toSet(), equals({
        'GLOBAL MARKETING',
        'PATANJALI PARIVAHAN PRIVATE LIMITED',
        'HIMALAYA WELLNESS COMPANY',
      }));
      expect(normalized['GLOBAL MARKETING'], equals([
        'GLOBAL-BANGLORE',
        'GLOBAL-DEL',
        'GLOBAL MARKETING REYN-DELHI',
        'GLOBAL REYN-MH',
        'GLOBAL-PUNJAB',
      ]));
      expect(normalized['PATANJALI PARIVAHAN PRIVATE LIMITED'], equals([
        'PATANJALI-HYDERABAD',
        'PATAN-KARANPURA',
        'PATANJALI-INDORE',
        'PATANJALI-BHOPAL',
        'PATANJALI-JALNA',
      ]));
    });

    test('isDepartmentValid enforces strict customer-scoped mapping', () {
      final master = MasterDataService.instance;

      // Valid matches
      expect(master.isDepartmentValid('GLOBAL-BANGLORE', 'GLOBAL MARKETING'), isTrue);
      expect(master.isDepartmentValid('GLOBAL MARKETING REYN-DELHI', 'Global Marketing'), isTrue);
      expect(master.isDepartmentValid('PATANJALI-BHOPAL', 'PATANJALI PARIVAHAN PRIVATE LIMITED'), isTrue);
      expect(master.isDepartmentValid('HIMALAYA-ZIRAKPUR ', 'HIMALAYA WELLNESS COMPANY'), isTrue);
      expect(master.isDepartmentValid('', 'GLOBAL MARKETING'), isTrue);

      // Cross-customer mismatches must fail
      expect(master.isDepartmentValid('HIMALAYA-DELHI', 'GLOBAL MARKETING'), isFalse);
      expect(master.isDepartmentValid('PATANJALI-HYDERABAD', 'GLOBAL MARKETING'), isFalse);
      expect(master.isDepartmentValid('GLOBAL-BANGLORE', 'PATANJALI PARIVAHAN PRIVATE LIMITED'), isFalse);
      expect(master.isDepartmentValid('HIMALAYA-DELHI', 'PATANJALI PARIVAHAN PRIVATE LIMITED'), isFalse);
      expect(master.isDepartmentValid('GLOBAL-DEL', 'HIMALAYA WELLNESS COMPANY'), isFalse);
    });
  });

  group('Android UI Customer Switch Clears Stale Department & Filters Dropdown', () {
    testWidgets('CustomizationDriverScreen filters departments per customer and clears incompatible department on switch', (tester) async {
      tester.view.physicalSize = const Size(900, 1800);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());

      final ctrl = BatchProcessingController(
        loadSavedSessionOnInit: false,
        ocrService: _StubOcrService(),
      );
      addTearDown(ctrl.dispose);

      final item = BatchItem(
        id: 'cust-dept-switch-1',
        fileName: 'lr.jpg',
        imagePath: '/tmp/lr.jpg',
        status: BatchItemStatus.completed,
        createdAt: DateTime(2026, 12, 26),
        record: {
          'grno (*)': '99001',
          'grdt *': '26-12-2026',
          'Customer Name *': 'HIMALAYA WELLNESS COMPANY',
          'Depatment Name': 'HIMALAYA-DELHI',
          'Counter': 'DELHI',
          'Vehicle No *': 'KA23B5235',
          'Vehicle Type *': '32 FT Open',
          'cngr *': 'HIMALAYA WELLNESS COMPANY',
          'cngrgstno *': '29AADFT3025B2ZK',
          'cnge *': 'DEST PHARMA',
          'goods': 'MIX GOODS',
          'Driver Name *': 'RAMESH',
          'Mobile no   *': '9876543210',
          'Liscense No *': 'MH12 20200001234',
          'Valid Up to *': '31-12-2030',
          'Loading Start date *': '26-12-2026',
          'LoadingTime': '10:00',
          'ShipmentNo': 'SHP-99001',
          'freight  *': '5000',
        },
      );
      ctrl.addItemDirectly(item);

      await tester.pumpWidget(
        MaterialApp(home: CustomizationDriverScreen(item: item, controller: ctrl)),
      );
      await tester.pumpAndSettle();

      final custField = find.byKey(const Key('custom_customer_field'));
      final deptField = find.byKey(const Key('custom_department_field'));

      // Initially Himalaya -> HIMALAYA-DELHI is preserved
      expect(tester.widget<TextField>(deptField).controller?.text, 'HIMALAYA-DELHI');

      // Switch Customer to GLOBAL MARKETING -> HIMALAYA-DELHI must be cleared automatically
      await tester.tap(custField);
      await tester.pumpAndSettle();
      await tester.enterText(custField, 'GLOBAL');
      await tester.pumpAndSettle();
      expect(find.text('GLOBAL MARKETING'), findsOneWidget);
      expect(find.text('GLOBAL MARKETING REYN'), findsNothing);
      await tester.tap(find.text('GLOBAL MARKETING'));
      await tester.pumpAndSettle();

      expect(tester.widget<TextField>(deptField).controller?.text, isEmpty);

      // Opening Department dropdown shows ONLY Global departments (including merged Reyn)
      await tester.tap(deptField);
      await tester.pumpAndSettle();
      expect(find.text('GLOBAL-BANGLORE'), findsOneWidget);
      expect(find.text('GLOBAL MARKETING REYN-DELHI'), findsOneWidget);
      expect(find.text('HIMALAYA-DELHI'), findsNothing);
      expect(find.text('PATANJALI-HYDERABAD'), findsNothing);

      // Select a Global department
      await tester.tap(find.text('GLOBAL MARKETING REYN-DELHI'));
      await tester.pumpAndSettle();
      expect(tester.widget<TextField>(deptField).controller?.text, 'GLOBAL MARKETING REYN-DELHI');

      // Switch Customer to PATANJALI PARIVAHAN PRIVATE LIMITED -> Global department cleared
      await tester.tap(custField);
      await tester.pumpAndSettle();
      await tester.enterText(custField, 'PATANJALI');
      await tester.pumpAndSettle();
      expect(find.text('PATANJALI PARIVAHAN PRIVATE LIMITED'), findsOneWidget);
      expect(find.text('PATANJALI PARIVAHAN PVT. LTD.-INDORE'), findsNothing);
      await tester.tap(find.text('PATANJALI PARIVAHAN PRIVATE LIMITED'));
      await tester.pumpAndSettle();

      expect(tester.widget<TextField>(deptField).controller?.text, isEmpty);

      // Opening Department dropdown shows ONLY Patanjali departments
      await tester.tap(deptField);
      await tester.pumpAndSettle();
      expect(find.text('PATANJALI-HYDERABAD'), findsOneWidget);
      expect(find.text('PATANJALI-INDORE'), findsOneWidget);
      expect(find.text('GLOBAL-BANGLORE'), findsNothing);
      expect(find.text('HIMALAYA-DELHI'), findsNothing);

      await tester.tap(find.text('PATANJALI-INDORE'));
      await tester.pumpAndSettle();
      expect(tester.widget<TextField>(deptField).controller?.text, 'PATANJALI-INDORE');

      // Typing a cross-customer department under Patanjali is rejected on Save & Verify
      await tester.tap(deptField);
      await tester.pumpAndSettle();
      await tester.enterText(deptField, 'HIMALAYA-DELHI');
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.text('Save & Verify'));
      await tester.tap(find.text('Save & Verify'));
      await tester.pumpAndSettle();
      expect(
        find.textContaining('not valid for customer "PATANJALI PARIVAHAN PRIVATE LIMITED"'),
        findsOneWidget,
      );
    });

    testWidgets('EditBiltyScreen customer dropdown exposes only grouped customers without separate Global/Patanjali entries', (tester) async {
      tester.view.physicalSize = const Size(900, 1800);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(() => tester.view.resetPhysicalSize());

      final ctrl = BatchProcessingController(
        loadSavedSessionOnInit: false,
        ocrService: _StubOcrService(),
      );
      addTearDown(ctrl.dispose);

      final item = BatchItem(
        id: 'edit-cust-group-1',
        fileName: 'lr.jpg',
        imagePath: '/tmp/lr.jpg',
        status: BatchItemStatus.completed,
        createdAt: DateTime(2026, 12, 26),
        record: {
          'grno (*)': '99002',
          'grdt *': '26-12-2026',
          'Customer Name *': '',
          'Depatment Name': 'HIMALAYA-DELHI',
        },
      );
      ctrl.addItemDirectly(item);

      await tester.pumpWidget(
        MaterialApp(home: EditBiltyScreen(item: item, controller: ctrl, initialTab: 0)),
      );
      await tester.pumpAndSettle();

      final custField = find.byKey(const Key('field_Customer Name *'));
      await tester.tap(custField);
      await tester.pumpAndSettle();
      await tester.enterText(custField, 'GLOBAL');
      await tester.pumpAndSettle();
      expect(find.text('GLOBAL MARKETING'), findsOneWidget);
      expect(find.text('GLOBAL MARKETING REYN'), findsNothing);
    });
  });
}
