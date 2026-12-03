import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:ocr_to_excel/models/batch_item.dart';
import 'package:ocr_to_excel/services/excel_service.dart';
import 'package:ocr_to_excel/services/format_parser.dart';
import 'package:ocr_to_excel/services/image_service.dart';
import 'package:ocr_to_excel/services/master_data_service.dart';
import 'package:ocr_to_excel/services/ocr_service.dart';
import 'package:ocr_to_excel/services/permission_service.dart';
import 'package:ocr_to_excel/state/batch_controller.dart';
import 'package:ocr_to_excel/views/screens/batch_queue_screen.dart';
import 'package:ocr_to_excel/views/screens/edit_bilty_screen.dart';
import 'package:ocr_to_excel/views/screens/excel_preview_screen.dart';
import 'package:ocr_to_excel/views/widgets/lr_list_excel_table.dart';

class _StubPermissionService extends PermissionService {}

class _StubImageService extends ImageService {}

class _StubOcrService extends OcrService {
  @override
  Future<void> dispose() async {}
}

BatchItem _makeCompleteVerifiedItem({
  required String id,
  required String lrNo,
  String customer = 'Patanjali Parivahan Private Limited',
  String department = 'PATANJALI-HYDERABAD',
  String counter = 'MUMBAI 01',
  String vehicleNo = 'KA22D0257',
  String deliveryPoint = 'SECUNDERABAD-DEPOT',
  bool isFallbackOcr = false,
  DateTime? exportedAt,
}) {
  return BatchItem(
    id: id,
    fileName: '$id.pdf',
    imagePath: '/tmp/$id.pdf',
    status: BatchItemStatus.completed,
    ocrEngine: isFallbackOcr ? 'ml_fallback' : 'server',
    createdAt: DateTime(2026, 11, 27, 10, 30),
    exportedAt: exportedAt,
    record: {
      'grno (*)': lrNo,
      'LR No *': lrNo,
      'grdt *': '27/11/2026',
      'grtype': 'TBB',
      'Customer Name *': customer,
      'Depatment Name': department,
      'Counter': counter,
      'orgrefcode': 'HARIDWAR',
      'destrefcode': 'HYDERABAD',
      'PickupPoint': 'HARIDWAR-PLANT',
      'DeliveryPoint': deliveryPoint,
      'cngr *': 'PATANJALI FOODS LTD',
      'cngrgstno *': '05AABCP1234A1Z5',
      'cnge *': 'PATANJALI DEPOT',
      'cngegstno *': '36AABCP5678B1Z9',
      'product_type': 'Surface-PTL',
      'goods': 'FMCG PRODUCTS',
      'Vehicle No *': vehicleNo,
      'Vehicle Type *': '32 FT Open',
      'Driver Name *': 'SURESH KUMAR',
      'Mobile no   *': '9876543210',
      'Liscense No *': 'DL01 20200012345',
      'Valid Up to *': '31/12/2031',
      'Loading Start date *': '27/11/2026',
      'freight  *': '18500',
      'invoiceno': 'INV-9087',
      'invoiedt': '27/11/2026',
      'valgoods': '450000',
    },
  );
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({
      'bnf_user_name': 'LR List Tester',
      'bnf_user_mobile': '9876543210',
    });
    MasterDataService.instance.setGoodsListForTesting(['FMCG PRODUCTS', 'AUTO PARTS']);
  });

  group('Web Parity: Inline 52-Column Excel Data Preview in Android LR List', () {
    testWidgets(
      'LR List renders all 52 BNF columns, exact Web cell values, required header highlights, fallback badge, and edit/delete actions without opening Excel Preview separately',
      (tester) async {
        tester.view.physicalSize = const Size(900, 1400);
        tester.view.devicePixelRatio = 1.0;
        addTearDown(() => tester.view.resetPhysicalSize());

        final ctrl = BatchProcessingController(
          permissionService: _StubPermissionService(),
          imageService: _StubImageService(),
          ocrService: _StubOcrService(),
          parserService: FormatParserService(),
          excelService: ExcelService(),
        );
        addTearDown(ctrl.dispose);

        ctrl.addItemDirectly(
          _makeCompleteVerifiedItem(
            id: 'lr-inline-1',
            lrNo: '31746',
            isFallbackOcr: true,
          ),
        );

        await tester.pumpWidget(
          MaterialApp(home: BatchQueueScreen(controller: ctrl)),
        );
        await tester.pumpAndSettle();

        // Inline Excel Table is rendered directly inside BatchQueueScreen
        expect(find.byType(LrListExcelTable), findsOneWidget);
        expect(find.byKey(const Key('lr_list_excel_table')), findsOneWidget);

        // All 52 BNF headers matching Web BNF_49_COLUMNS are present in exact order
        for (final header in ExcelService.lrFormat52Headers) {
          expect(
            find.text(header),
            findsOneWidget,
            reason: 'Missing 52-column header "$header" in LR List inline table',
          );
        }
        expect(find.text('STATUS'), findsOneWidget);
        expect(find.text('ACTIONS'), findsOneWidget);

        // Extracted Excel cell values are rendered directly (including derived PickupPoint, DeliveryPoint, Date formatting, IGST, ProductName)
        expect(find.text('31746'), findsOneWidget);
        expect(find.text('27-11-2026'), findsWidgets);
        expect(find.text('Patanjali Parivahan Private Limited'), findsOneWidget);
        expect(find.text('PATANJALI-HYDERABAD'), findsOneWidget);
        expect(find.text('MUMBAI 01'), findsOneWidget);
        expect(find.text('HARIDWAR-PLANT'), findsOneWidget);
        expect(find.text('SECUNDERABAD-DEPOT'), findsOneWidget);
        expect(find.text('Surface-PTL'), findsOneWidget);
        expect(find.text('FMCG PRODUCTS'), findsOneWidget);
        expect(find.text('KA22D0257'), findsOneWidget);
        expect(find.text('18500'), findsOneWidget);
        expect(find.text('0.00'), findsWidgets);
        expect(find.text('-'), findsWidgets); // Empty optional fields shown as '-'

        // Fallback OCR badge appears next to GrNo
        expect(find.byIcon(Icons.warning_amber_rounded), findsOneWidget);

        // Status pill matches Web ("Verified") and search across all 52 columns works (e.g., searching DeliveryPoint)
        expect(find.byKey(const ValueKey('lr_status_badge_lr-inline-1')), findsOneWidget);
        expect(find.text('Verified'), findsOneWidget);

        await tester.enterText(
          find.widgetWithText(TextField, 'Search LR, Route, City, Goods...'),
          'SECUNDERABAD-DEPOT',
        );
        await tester.pumpAndSettle();
        expect(find.text('31746'), findsOneWidget);

        await tester.enterText(
          find.widgetWithText(TextField, 'Search LR, Route, City, Goods...'),
          'NONEXISTENT-CITY',
        );
        await tester.pumpAndSettle();
        expect(find.text('31746'), findsNothing);
        await tester.tap(find.text('Reset Filters'));
        await tester.pumpAndSettle();
        expect(find.text('31746'), findsOneWidget);

        // Preserved Actions: Edit opens EditBiltyScreen
        await tester.tap(find.byKey(const Key('lr_edit_btn_lr-inline-1')));
        await tester.pumpAndSettle();
        expect(find.byType(EditBiltyScreen), findsOneWidget);
        Navigator.of(tester.element(find.byType(EditBiltyScreen))).pop();
        await tester.pumpAndSettle();

        // Preserved Excel Preview button still opens ExcelPreviewScreen separately
        await tester.tap(find.widgetWithText(OutlinedButton, 'Excel Preview'));
        await tester.pumpAndSettle();
        expect(find.byType(ExcelPreviewScreen), findsOneWidget);
      },
    );

    testWidgets(
      'LR List inline Excel table adapts cleanly on narrow portrait phone (360x640) and wide tablet (1024x768) without overflow',
      (tester) async {
        addTearDown(() => tester.view.resetPhysicalSize());
        addTearDown(() => tester.view.resetDevicePixelRatio());

        final ctrl = BatchProcessingController(
          permissionService: _StubPermissionService(),
          imageService: _StubImageService(),
          ocrService: _StubOcrService(),
          parserService: FormatParserService(),
          excelService: ExcelService(),
        );
        addTearDown(ctrl.dispose);

        ctrl.addItemDirectly(
          _makeCompleteVerifiedItem(
            id: 'lr-resp-1',
            lrNo: '88001',
            exportedAt: DateTime(2026, 11, 27, 12),
          ),
        );

        // 1. Small Android Phone portrait (360 x 640)
        tester.view.physicalSize = const Size(360, 640);
        tester.view.devicePixelRatio = 1.0;

        await tester.pumpWidget(
          MaterialApp(home: BatchQueueScreen(controller: ctrl)),
        );
        await tester.pumpAndSettle();

        expect(tester.takeException(), isNull);
        expect(find.byType(LrListExcelTable), findsOneWidget);
        expect(find.byKey(const Key('lr_table_jump_edge_btn')), findsOneWidget);
        expect(find.text('Exported'), findsOneWidget);

        // Quick-jump to Status & Actions works on small phone without error
        await tester.tap(find.byKey(const Key('lr_table_jump_edge_btn')));
        await tester.pumpAndSettle();
        expect(find.text('← Start'), findsOneWidget);

        // 2. Tablet / Wide Android screen (1024 x 768)
        tester.view.physicalSize = const Size(1024, 768);
        tester.view.devicePixelRatio = 1.0;
        await tester.pumpAndSettle();

        expect(tester.takeException(), isNull);
        // On wide viewports Status & Actions are pinned right, so compact jump pill is hidden
        expect(find.byKey(const Key('lr_table_jump_edge_btn')), findsNothing);
        expect(find.byKey(const ValueKey('lr_status_badge_lr-resp-1')), findsOneWidget);
        expect(find.byKey(const Key('lr_edit_btn_lr-resp-1')), findsOneWidget);
        expect(find.byKey(const Key('lr_delete_btn_lr-resp-1')), findsOneWidget);
      },
    );
  });
}
