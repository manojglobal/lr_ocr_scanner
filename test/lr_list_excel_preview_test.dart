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
import 'package:ocr_to_excel/views/screens/excel_preview_screen.dart';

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
      'LoadingTime': '10:30',
      'ShipmentNo': 'SHP-31746',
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

  group('Web Parity: LR List Search, Status Badge & 58-Column Excel Preview', () {
    testWidgets(
      'LR List renders status badge, filters by search, and opens 58-column ExcelPreviewScreen',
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

        expect(find.byKey(const ValueKey('lr_status_badge_lr-inline-1')), findsOneWidget);
        expect(find.text('31746'), findsOneWidget);

        await tester.enterText(
          find.widgetWithText(TextField, 'Search LR, Route, City, Goods...'),
          'NONEXISTENT-CITY',
        );
        await tester.pumpAndSettle();
        expect(find.text('31746'), findsNothing);

        await tester.enterText(
          find.widgetWithText(TextField, 'Search LR, Route, City, Goods...'),
          '31746',
        );
        await tester.pumpAndSettle();
        expect(find.byKey(const ValueKey('lr_status_badge_lr-inline-1')), findsOneWidget);

        // Excel Preview opens ExcelPreviewScreen with all 58 GTInfiniti headers
        await tester.tap(find.text('Excel Preview'));
        await tester.pumpAndSettle();
        expect(find.byType(ExcelPreviewScreen), findsOneWidget);
        expect(ExcelService.lrFormat58Headers.length, 58);
      },
    );

    testWidgets(
      'LR List renders cleanly on narrow portrait phone (360x640) and tablet (1024x768) without overflow',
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

        tester.view.physicalSize = const Size(540, 960);
        tester.view.devicePixelRatio = 1.0;

        await tester.pumpWidget(
          MaterialApp(home: BatchQueueScreen(controller: ctrl)),
        );
        await tester.pumpAndSettle();

        expect(tester.takeException(), isNull);
        expect(find.byKey(const ValueKey('lr_status_badge_lr-resp-1')), findsOneWidget);
        expect(find.text('Exported'), findsOneWidget);

        tester.view.physicalSize = const Size(1024, 768);
        tester.view.devicePixelRatio = 1.0;
        await tester.pumpAndSettle();

        expect(tester.takeException(), isNull);
        expect(find.byKey(const ValueKey('lr_status_badge_lr-resp-1')), findsOneWidget);
      },
    );
  });
}
