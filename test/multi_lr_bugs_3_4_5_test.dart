import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:ocr_to_excel/models/batch_item.dart';
import 'package:ocr_to_excel/models/extraction_result.dart';
import 'package:ocr_to_excel/services/app_config_service.dart';
import 'package:ocr_to_excel/services/excel_service.dart';
import 'package:ocr_to_excel/services/format_parser.dart';
import 'package:ocr_to_excel/services/gemini_backend_service.dart';
import 'package:ocr_to_excel/services/image_service.dart';
import 'package:ocr_to_excel/services/ocr_service.dart';
import 'package:ocr_to_excel/services/permission_service.dart';
import 'package:ocr_to_excel/state/batch_controller.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _StubPermissionService extends PermissionService {
  @override
  Future<bool> requestGalleryPermission() async => true;

  @override
  Future<bool> isGalleryPermanentlyDenied() async => false;
}

class _StubImageService extends ImageService {}

class _StubOcrService extends OcrService {
  @override
  Future<void> dispose() async {}
}

class _StubGeminiService extends GeminiBackendService {
  ExtractionResult Function(String path)? onExtractSingle;

  @override
  Future<List<Map<String, dynamic>>> getPreviousUploads({
    String? userId,
    String? userMobile,
    String? sessionToken,
  }) async =>
      const [];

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
    return onExtractSingle!(imagePath);
  }
}

ExtractionResult _docResult(
  String lrNo, {
  String savedFilename = '',
  String batchId = 'MB_TEST',
  int groupIndex = 0,
  int groupCount = 3,
  String cust = 'ABC Logistics',
}) {
  return ExtractionResult.success(
    data: {
      'LR No *': lrNo,
      'grno': lrNo,
      'Customer Name *': cust,
      'cngr *': cust,
      'cnge *': 'XYZ Receiver',
      if (savedFilename.isNotEmpty) 'saved_filename': savedFilename,
      'multi_lr_batch_id': batchId,
      'source_filename': 'invoice.pdf',
      'source_total_pages': '$groupCount',
      'group_index': '$groupIndex',
      'group_count': '$groupCount',
    },
    missingFields: const [],
    rawText: 'LR $lrNo',
  );
}

BatchItem _verifiedItem(String id, String lrNo, {String fileName = 'verified_old.pdf'}) {
  return BatchItem(
    id: id,
    imagePath: '/tmp/$fileName',
    fileName: fileName,
    createdAt: DateTime.now(),
    status: BatchItemStatus.completed,
    record: {
      'LR No *': lrNo,
      'grno': lrNo,
      'Customer Name *': 'ABC Logistics',
      'is_verified': 'true',
      'saved_filename': 'saved_$id.pdf',
    },
  );
}

BatchItem _pendingUpload(String id, String path, String fileName) {
  return BatchItem(
    id: id,
    imagePath: path,
    fileName: fileName,
    createdAt: DateTime.now(),
    status: BatchItemStatus.pending,
    record: const {},
  );
}

BatchProcessingController _makeController(_StubGeminiService gemini) {
  return BatchProcessingController(
    permissionService: _StubPermissionService(),
    imageService: _StubImageService(),
    ocrService: _StubOcrService(),
    parserService: FormatParserService(),
    excelService: ExcelService(),
    geminiService: gemini,
    useGeminiBackend: true,
    loadSavedSessionOnInit: false,
  );
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  late Directory tempDir;

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    tempDir = await Directory.systemTemp.createTemp('multi_lr_bugs_');
    await AppConfigService.instance.updateBaseUrl('http://127.0.0.1:8000', manual: true);
  });

  tearDown(() async {
    if (await tempDir.exists()) {
      await tempDir.delete(recursive: true);
    }
  });

  Future<String> writeDummyPdf(String name, String content) async {
    final f = File('${tempDir.path}/$name');
    await f.writeAsString(content);
    return f.path;
  }

  List<String> lrNumbers(BatchProcessingController ctrl) => ctrl.items
      .where((i) => !i.isVerified)
      .map((i) => BatchProcessingController.extractLrNoFromRecord(i.record))
      .toList();

  group('Bug 3 — multiDocuments checked before single-LR duplicate check', () {
    test('first LR duplicate, remaining 2 new -> preserves verified LR and adds 2', () async {
      final path = await writeDummyPdf('batch_1.pdf', 'pdf-1');
      final gemini = _StubGeminiService()
        ..onExtractSingle = (_) {
          final docs = [
            _docResult('101', savedFilename: 's1.pdf', groupIndex: 0),
            _docResult('102', savedFilename: 's2.pdf', groupIndex: 1),
            _docResult('103', savedFilename: 's3.pdf', groupIndex: 2),
          ];
          return ExtractionResult.success(
            data: Map<String, String>.from(docs.first.data),
            missingFields: const [],
            rawText: 'multi',
            multiDocuments: docs,
          );
        };
      final ctrl = _makeController(gemini);
      ctrl.addItemDirectly(_verifiedItem('v101', '101'));
      ctrl.addItemDirectly(_pendingUpload('u1', path, 'batch_1.pdf'));
      await ctrl.processQueue();

      expect(ctrl.items.where((i) => i.isVerified).map((i) => i.id), ['v101']);
      expect(lrNumbers(ctrl), ['102', '103']);
      expect(ctrl.duplicateNoticePending, isTrue);
      expect(ctrl.duplicateNoticeTitle, 'Duplicate LR');
      expect(ctrl.duplicateNoticeMessage, contains('101'));
    });

    test('second LR duplicate -> adds 2 new', () async {
      final path = await writeDummyPdf('batch_2.pdf', 'pdf-2');
      final gemini = _StubGeminiService()
        ..onExtractSingle = (_) {
          final docs = [
            _docResult('101', savedFilename: 's1.pdf', groupIndex: 0),
            _docResult('102', savedFilename: 's2.pdf', groupIndex: 1),
            _docResult('103', savedFilename: 's3.pdf', groupIndex: 2),
          ];
          return ExtractionResult.success(
            data: Map<String, String>.from(docs.first.data),
            missingFields: const [],
            rawText: 'multi',
            multiDocuments: docs,
          );
        };
      final ctrl = _makeController(gemini);
      ctrl.addItemDirectly(_verifiedItem('v102', '102'));
      ctrl.addItemDirectly(_pendingUpload('u2', path, 'batch_2.pdf'));
      await ctrl.processQueue();

      expect(lrNumbers(ctrl), ['101', '103']);
      expect(ctrl.duplicateNoticeMessage, contains('102'));
    });

    test('last LR duplicate -> adds 2 new', () async {
      final path = await writeDummyPdf('batch_3.pdf', 'pdf-3');
      final gemini = _StubGeminiService()
        ..onExtractSingle = (_) {
          final docs = [
            _docResult('101', savedFilename: 's1.pdf', groupIndex: 0),
            _docResult('102', savedFilename: 's2.pdf', groupIndex: 1),
            _docResult('103', savedFilename: 's3.pdf', groupIndex: 2),
          ];
          return ExtractionResult.success(
            data: Map<String, String>.from(docs.first.data),
            missingFields: const [],
            rawText: 'multi',
            multiDocuments: docs,
          );
        };
      final ctrl = _makeController(gemini);
      ctrl.addItemDirectly(_verifiedItem('v103', '103'));
      ctrl.addItemDirectly(_pendingUpload('u3', path, 'batch_3.pdf'));
      await ctrl.processQueue();

      expect(lrNumbers(ctrl), ['101', '102']);
      expect(ctrl.duplicateNoticeMessage, contains('103'));
    });

    test('all 3 LRs already verified -> adds 0', () async {
      final path = await writeDummyPdf('batch_all_dup.pdf', 'pdf-4');
      final gemini = _StubGeminiService()
        ..onExtractSingle = (_) {
          final docs = [
            _docResult('101', savedFilename: 's1.pdf', groupIndex: 0),
            _docResult('102', savedFilename: 's2.pdf', groupIndex: 1),
            _docResult('103', savedFilename: 's3.pdf', groupIndex: 2),
          ];
          return ExtractionResult.success(
            data: Map<String, String>.from(docs.first.data),
            missingFields: const [],
            rawText: 'multi',
            multiDocuments: docs,
          );
        };
      final ctrl = _makeController(gemini);
      ctrl.addItemDirectly(_verifiedItem('v101', '101'));
      ctrl.addItemDirectly(_verifiedItem('v102', '102'));
      ctrl.addItemDirectly(_verifiedItem('v103', '103'));
      ctrl.addItemDirectly(_pendingUpload('u4', path, 'batch_all_dup.pdf'));
      await ctrl.processQueue();

      expect(lrNumbers(ctrl), isEmpty);
      expect(ctrl.items.where((i) => i.isVerified).length, 3);
      expect(ctrl.duplicateNoticePending, isTrue);
      expect(ctrl.duplicateNoticeMessage, contains('All detected LRs already exist'));
    });

    test('all 3 LRs new -> adds 3 with no warning', () async {
      final path = await writeDummyPdf('batch_new.pdf', 'pdf-5');
      final gemini = _StubGeminiService()
        ..onExtractSingle = (_) {
          final docs = [
            _docResult('101', savedFilename: 's1.pdf', groupIndex: 0),
            _docResult('102', savedFilename: 's2.pdf', groupIndex: 1),
            _docResult('103', savedFilename: 's3.pdf', groupIndex: 2),
          ];
          return ExtractionResult.success(
            data: Map<String, String>.from(docs.first.data),
            missingFields: const [],
            rawText: 'multi',
            multiDocuments: docs,
          );
        };
      final ctrl = _makeController(gemini);
      ctrl.addItemDirectly(_pendingUpload('u5', path, 'batch_new.pdf'));
      await ctrl.processQueue();

      expect(lrNumbers(ctrl), ['101', '102', '103']);
      expect(ctrl.duplicateNoticePending, isFalse);
    });

    test('single-LR duplicate and new remain unchanged', () async {
      final dupPath = await writeDummyPdf('single_dup.pdf', 'single-dup');
      final newPath = await writeDummyPdf('single_new.pdf', 'single-new');
      final gemini = _StubGeminiService()
        ..onExtractSingle = (p) => ExtractionResult.success(
              data: {
                'LR No *': p.contains('dup') ? '701' : '702',
                'grno': p.contains('dup') ? '701' : '702',
                'Customer Name *': 'ABC Logistics',
              },
              missingFields: const [],
              rawText: 'single',
            );
      final ctrl = _makeController(gemini);
      ctrl.addItemDirectly(_verifiedItem('v701', '701', fileName: 'other.pdf'));
      ctrl.addItemDirectly(_pendingUpload('us1', dupPath, 'single_dup.pdf'));
      await ctrl.processQueue();
      expect(lrNumbers(ctrl), isEmpty);
      expect(ctrl.duplicateNoticePending, isTrue);

      ctrl.acknowledgeDuplicateNotice();
      ctrl.addItemDirectly(_pendingUpload('us2', newPath, 'single_new.pdf'));
      await ctrl.processQueue();
      expect(lrNumbers(ctrl), ['702']);
      expect(ctrl.duplicateNoticePending, isFalse);
    });
  });

  group('Bug 4 — intra-PDF deduplication and split filename scoping', () {
    test('duplicate LR twice, three times, and with extra spaces -> added once', () async {
      final path = await writeDummyPdf('dup_in_pdf.pdf', 'dup-in-pdf');
      final gemini = _StubGeminiService()
        ..onExtractSingle = (_) {
          final docs = [
            _docResult('101', savedFilename: 's1.pdf', groupIndex: 0, groupCount: 5),
            _docResult(' 101 ', savedFilename: 's2.pdf', groupIndex: 1, groupCount: 5),
            _docResult('101', savedFilename: 's3.pdf', groupIndex: 2, groupCount: 5),
            _docResult('102', savedFilename: 's4.pdf', groupIndex: 3, groupCount: 5),
            _docResult('1 02', savedFilename: 's5.pdf', groupIndex: 4, groupCount: 5),
          ];
          return ExtractionResult.success(
            data: Map<String, String>.from(docs.first.data),
            missingFields: const [],
            rawText: 'multi',
            multiDocuments: docs,
          );
        };
      final ctrl = _makeController(gemini);
      ctrl.addItemDirectly(_pendingUpload('ui1', path, 'dup_in_pdf.pdf'));
      await ctrl.processQueue();

      expect(lrNumbers(ctrl), ['101', '102']);
      expect(ctrl.duplicateNoticePending, isTrue);
    });

    test('same PDF filename with different LR numbers -> allows new LRs', () async {
      final path = await writeDummyPdf('invoice.pdf', 'new-invoice-content');
      final gemini = _StubGeminiService()
        ..onExtractSingle = (_) {
          final docs = [
            _docResult('103', savedFilename: 'split_103.pdf', groupIndex: 0, groupCount: 2),
            _docResult('104', savedFilename: 'split_104.pdf', groupIndex: 1, groupCount: 2),
          ];
          return ExtractionResult.success(
            data: Map<String, String>.from(docs.first.data),
            missingFields: const [],
            rawText: 'multi',
            multiDocuments: docs,
          );
        };
      final ctrl = _makeController(gemini);
      ctrl.addItemDirectly(_verifiedItem('v101', '101', fileName: 'invoice.pdf'));
      ctrl.addItemDirectly(_verifiedItem('v102', '102', fileName: 'invoice.pdf'));
      ctrl.addItemDirectly(_pendingUpload('ui2', path, 'invoice.pdf'));
      await ctrl.processQueue();

      expect(lrNumbers(ctrl), ['103', '104']);
      expect(ctrl.duplicateNoticePending, isFalse);
    });

    test('multiple missing LR numbers are not rejected solely because empty', () async {
      final path = await writeDummyPdf('missing_lr.pdf', 'missing-lr');
      final gemini = _StubGeminiService()
        ..onExtractSingle = (_) {
          final docs = [
            _docResult('', savedFilename: 'split_a.pdf', groupIndex: 0, groupCount: 2, cust: 'Party A'),
            _docResult('', savedFilename: 'split_b.pdf', groupIndex: 1, groupCount: 2, cust: 'Party B'),
          ];
          return ExtractionResult.success(
            data: Map<String, String>.from(docs.first.data),
            missingFields: const [],
            rawText: 'multi',
            multiDocuments: docs,
          );
        };
      final ctrl = _makeController(gemini);
      ctrl.addItemDirectly(_pendingUpload('ui3', path, 'missing_lr.pdf'));
      await ctrl.processQueue();

      expect(ctrl.items.where((i) => !i.isVerified).length, 2);
      expect(ctrl.duplicateNoticePending, isFalse);
    });
  });

  group('Bug 5 — Android handles failed_groups and MULTI_LR_FAILED', () {
    test('GeminiBackendService parses failed_groups (2 ok + 1 failed and 1 ok + 2 failed)', () async {
      final pdfPath = await writeDummyPdf('partial.pdf', 'pdf-bytes');
      final prevOverrides = HttpOverrides.current;
      HttpOverrides.global = null;
      addTearDown(() => HttpOverrides.global = prevOverrides);
      int nextStatus = 200;
      Map<String, dynamic> nextBody = const {};
      final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
      addTearDown(() => server.close(force: true));
      server.listen((req) async {
        await req.drain<void>();
        req.response.statusCode = nextStatus;
        req.response.headers.contentType = ContentType.json;
        req.response.write(jsonEncode(nextBody));
        await req.response.close();
      });
      await AppConfigService.instance.updateBaseUrl('http://127.0.0.1:${server.port}', manual: true);

      nextStatus = 200;
      nextBody = {
        'success': true,
        'multi_lr': true,
        'batch_id': 'MB_P1',
        'source_filename': 'partial.pdf',
        'total_pages': 3,
        'lr_count': 2,
        'failed_count': 1,
        'failed_groups': [
          {'group_index': 1, 'lr_number': '102', 'pages': [2], 'error': 'Invalid LR'}
        ],
        'documents': [
          {'document_title': 'LR 101', 'data': {'LR No *': '101'}},
          {'document_title': 'LR 103', 'data': {'LR No *': '103'}},
        ],
      };
      final res1 = await GeminiBackendService().extractHandwriting(pdfPath);
      expect(res1.status, ExtractionStatus.completed);
      expect(res1.multiDocuments.length, 2);
      expect(res1.multiLrWarning, contains('LR 102 (Pages 2): Invalid LR'));

      nextBody = {
        'success': true,
        'multi_lr': true,
        'batch_id': 'MB_P2',
        'source_filename': 'partial.pdf',
        'total_pages': 3,
        'lr_count': 1,
        'failed_count': 2,
        'failed_groups': [
          {'group_index': 1, 'lr_number': '', 'pages': [2], 'error': 'Blur'},
          {'group_index': 2, 'lr_number': '103', 'pages': [3], 'error': 'Timeout'},
        ],
        'documents': [
          {'document_title': 'LR 101', 'data': {'LR No *': '101'}},
        ],
      };
      final res2 = await GeminiBackendService().extractHandwriting(pdfPath);
      expect(res2.status, ExtractionStatus.completed);
      expect(res2.multiDocuments.length, 1);
      expect(res2.multiLrWarning, contains('Pages 2: Blur'));
      expect(res2.multiLrWarning, contains('LR 103 (Pages 3): Timeout'));

      // Missing/empty failed_groups -> no warning
      nextBody = {
        'success': true,
        'multi_lr': true,
        'batch_id': 'MB_OK',
        'documents': [
          {'document_title': 'LR 101', 'data': {'LR No *': '101'}},
          {'document_title': 'LR 102', 'data': {'LR No *': '102'}},
          {'document_title': 'LR 103', 'data': {'LR No *': '103'}},
        ],
      };
      final res3 = await GeminiBackendService().extractHandwriting(pdfPath);
      expect(res3.status, ExtractionStatus.completed);
      expect(res3.multiDocuments.length, 3);
      expect(res3.multiLrWarning, isNull);

      // All failed (422 MULTI_LR_FAILED) preserves error code and message
      nextStatus = 422;
      nextBody = {
        'success': false,
        'error_code': 'MULTI_LR_FAILED',
        'message': 'Multiple LRs were detected in the PDF, but none could be extracted cleanly.',
      };
      final res4 = await GeminiBackendService().extractHandwriting(pdfPath);
      expect(res4.status, ExtractionStatus.failed);
      expect(res4.errorCode, 'MULTI_LR_FAILED');
      expect(res4.isMultipleLrs, isFalse);
      expect(res4.message, contains('none could be extracted'));
    });

    test('BatchController surfaces partial failure warning and MULTI_LR_FAILED', () async {
      final path1 = await writeDummyPdf('partial_ctrl.pdf', 'p-ctrl');
      final gemini = _StubGeminiService()
        ..onExtractSingle = (_) {
          final docs = [
            _docResult('101', savedFilename: 's1.pdf', groupIndex: 0),
            _docResult('103', savedFilename: 's3.pdf', groupIndex: 1),
          ];
          return ExtractionResult.success(
            data: Map<String, String>.from(docs.first.data),
            missingFields: const [],
            rawText: 'multi',
            multiDocuments: docs,
            multiLrWarning: 'The following LR(s) could not be extracted automatically:\nLR 102 (Pages 2): Invalid LR',
          );
        };
      final ctrl = _makeController(gemini);
      ctrl.addItemDirectly(_pendingUpload('up1', path1, 'partial_ctrl.pdf'));
      await ctrl.processQueue();

      expect(lrNumbers(ctrl), ['101', '103']);
      expect(ctrl.duplicateNoticePending, isTrue);
      expect(ctrl.duplicateNoticeTitle, 'Some LRs Need Attention');
      expect(ctrl.duplicateNoticeMessage, contains('LR 102 (Pages 2): Invalid LR'));

      // All failed via MULTI_LR_FAILED
      ctrl.acknowledgeDuplicateNotice();
      final path2 = await writeDummyPdf('all_fail.pdf', 'all-fail');
      gemini.onExtractSingle = (_) => ExtractionResult.failure(
            errorCode: 'MULTI_LR_FAILED',
            errorMessage: 'Multiple LRs were detected in the PDF, but none could be extracted cleanly.',
          );
      ctrl.addItemDirectly(_pendingUpload('up2', path2, 'all_fail.pdf'));
      await ctrl.processQueue();
      expect(lrNumbers(ctrl), ['101', '103']);
      expect(ctrl.duplicateNoticePending, isTrue);
      expect(ctrl.duplicateNoticeTitle, 'Unable to Extract LRs');
      expect(ctrl.duplicateNoticeMessage, contains('none could be extracted'));
    });
  });

  group('Removed-during-OCR guard (early activeIndex check + if/else)', () {
    test('multi-LR removed mid-OCR stops without popup or deleting existing unverified LR', () async {
      final path = await writeDummyPdf('removed_multi.pdf', 'rm-multi');
      late BatchProcessingController ctrl;
      final gemini = _StubGeminiService()
        ..onExtractSingle = (_) {
          // Simulate user removing the pending upload from LR List while OCR is running
          ctrl.removeItem('rm_multi');
          final docs = [
            _docResult('101', savedFilename: 's1.pdf', groupIndex: 0, groupCount: 2),
            _docResult('102', savedFilename: 's2.pdf', groupIndex: 1, groupCount: 2),
          ];
          return ExtractionResult.success(
            data: Map<String, String>.from(docs.first.data),
            missingFields: const [],
            rawText: 'multi',
            multiDocuments: docs,
          );
        };
      ctrl = _makeController(gemini);
      ctrl.addItemDirectly(BatchItem(
        id: 'existing_unv_101',
        imagePath: '/tmp/other_101.pdf',
        fileName: 'other_101.pdf',
        createdAt: DateTime.now(),
        status: BatchItemStatus.completed,
        record: const {'LR No *': '101', 'grno': '101', 'pending_verification': 'true'},
      ));
      ctrl.addItemDirectly(_verifiedItem('v101', '101'));
      ctrl.addItemDirectly(_pendingUpload('rm_multi', path, 'removed_multi.pdf'));
      await ctrl.processQueue();

      expect(ctrl.duplicateNoticePending, isFalse);
      expect(ctrl.items.any((i) => i.id == 'existing_unv_101'), isTrue);
      expect(ctrl.items.any((i) => i.id == 'v101'), isTrue);
      expect(ctrl.items.any((i) => i.id == 'rm_multi'), isFalse);
    });

    test('single-LR removed mid-OCR stops without popup or deleting existing unverified LR', () async {
      final path = await writeDummyPdf('removed_single.pdf', 'rm-single');
      late BatchProcessingController ctrl;
      final gemini = _StubGeminiService()
        ..onExtractSingle = (_) {
          ctrl.removeItem('rm_single');
          return ExtractionResult.success(
            data: {'LR No *': '101', 'grno': '101', 'Customer Name *': 'ABC Logistics'},
            missingFields: const [],
            rawText: 'single',
          );
        };
      ctrl = _makeController(gemini);
      ctrl.addItemDirectly(BatchItem(
        id: 'existing_unv_101',
        imagePath: '/tmp/other_101.pdf',
        fileName: 'other_101.pdf',
        createdAt: DateTime.now(),
        status: BatchItemStatus.completed,
        record: const {'LR No *': '101', 'grno': '101', 'pending_verification': 'true'},
      ));
      ctrl.addItemDirectly(_verifiedItem('v101', '101'));
      ctrl.addItemDirectly(_pendingUpload('rm_single', path, 'removed_single.pdf'));
      await ctrl.processQueue();

      expect(ctrl.duplicateNoticePending, isFalse);
      expect(ctrl.items.any((i) => i.id == 'existing_unv_101'), isTrue);
      expect(ctrl.items.any((i) => i.id == 'v101'), isTrue);
      expect(ctrl.items.any((i) => i.id == 'rm_single'), isFalse);
    });
  });

  group('Cloud sync preserves top-level multi-LR metadata', () {
    test('fromCloudDoc and toCloudDoc round-trip multi-LR fields including group_index 0', () {
      final item = BatchItem.fromCloudDoc({
        'id': 'LR_CLOUD_1',
        'filename': 'shipment.pdf',
        'page_count': 2,
        'multi_lr_batch_id': 'MB_CLOUD_1',
        'source_filename': 'shipment.pdf',
        'source_total_pages': 4,
        'source_file_url': '/snapshots/orig.pdf',
        'source_saved_filename': 'orig.pdf',
        'group_index': 0,
        'group_count': 2,
        'data': {'LR No *': '34710', 'grno': '34710'},
      });

      expect(item.record['multi_lr_batch_id'], 'MB_CLOUD_1');
      expect(item.record['source_filename'], 'shipment.pdf');
      expect(item.record['source_total_pages'], '4');
      expect(item.record['source_file_url'], '/snapshots/orig.pdf');
      expect(item.record['source_saved_filename'], 'orig.pdf');
      expect(item.record['group_index'], '0');
      expect(item.record['group_count'], '2');

      final out = item.toCloudDoc();
      expect(out['multi_lr_batch_id'], 'MB_CLOUD_1');
      expect(out['source_filename'], 'shipment.pdf');
      expect(out['source_total_pages'], '4');
      expect(out['source_file_url'], '/snapshots/orig.pdf');
      expect(out['source_saved_filename'], 'orig.pdf');
      expect(out['group_index'], '0');
      expect(out['group_count'], '2');

      // Single-LR items stay clean without empty multi-LR keys
      final single = _verifiedItem('s1', '900').toCloudDoc();
      expect(single.containsKey('multi_lr_batch_id'), isFalse);
    });
  });
}
