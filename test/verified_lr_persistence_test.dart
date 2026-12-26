import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:ocr_to_excel/models/batch_item.dart';
import 'package:ocr_to_excel/services/app_config_service.dart';
import 'package:ocr_to_excel/services/gemini_backend_service.dart';
import 'package:ocr_to_excel/services/ocr_service.dart';
import 'package:ocr_to_excel/state/batch_controller.dart';
import 'package:ocr_to_excel/views/login_screen.dart';
import 'package:ocr_to_excel/views/home_screen.dart';

class _StubOcrService extends OcrService {
  @override
  Future<void> dispose() async {}
}

class _MockLoginGeminiService extends GeminiBackendService {
  final String issuedToken;
  final String customServerUrl;
  _MockLoginGeminiService({required this.issuedToken, required this.customServerUrl});

  @override
  String get serverUrl => customServerUrl;

  @override
  Future<Map<String, dynamic>> directLogin(String mobile, {String? name}) async {
    return {
      'success': true,
      'token': issuedToken,
      'user': {'id': '7d6f2e74', 'mobile': mobile, 'name': (name ?? '').isEmpty ? 'Maurya' : name},
    };
  }

  @override
  Future<Map<String, dynamic>> validateSession(String token) async {
    return {
      'valid': true,
      'user': {'id': '7d6f2e74', 'mobile': '8009970417', 'name': 'Maurya'},
      'statusCode': 200,
    };
  }

  @override
  Future<List<Map<String, dynamic>>> getPreviousUploads({
    String? userId,
    String? userMobile,
    String? sessionToken,
  }) async =>
      const [];
}

BatchItem _makeVerifiedItem(String id, String lrNo) {
  return BatchItem(
    id: id,
    fileName: '$lrNo.pdf',
    imagePath: '/tmp/$lrNo.pdf',
    status: BatchItemStatus.completed,
    createdAt: DateTime(2026, 12, 26, 10, 0),
    editedAt: DateTime(2026, 12, 26, 10, 5),
    currentVersion: 2,
    record: {
      'grno (*)': lrNo,
      'LR No *': lrNo,
      'grdt *': '26-12-2026',
      'Customer Name *': 'GLOBAL MARKETING',
      'Vehicle No *': 'MH12AB1234',
      'Vehicle Type *': '32 FT Open',
      'ShipmentNo': 'SHP-$lrNo',
      'cngr *': 'UNICHARM INDIA PVT LTD',
      'cnge *': 'GLOBAL MARKETING',
      'cngrgstno *': '06AABCU0113A2ZA',
      'goods': 'MIX GOODS',
      'Driver Name *': 'RAMESH',
      'Mobile no   *': '9876543210',
      'Liscense No *': 'MH12 20200001234',
      'Valid Up to *': '31-12-2030',
      'Loading Start date *': '26-12-2026',
      'LoadingTime': '10:30',
      'freight  *': '12000',
      'Counter': 'DELHI',
      'saved_filename': 'saved_$lrNo.pdf',
      'is_verified': 'true',
    },
  );
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    AppConfigService.instance.setSessionToken(null);
  });

  group('Verified LR Persistence Across Logout, Re-Login, App Restart & Isolation', () {
    test('Verified LRs survive logout -> re-login and app restart (even if cloud is unreachable)', () async {
      final ctrl = BatchProcessingController(
        useGeminiBackend: true,
        loadSavedSessionOnInit: false,
        ocrService: _StubOcrService(),
      );
      addTearDown(ctrl.dispose);

      // 1. User A logs in and verifies an LR
      ctrl.setActiveUser('8009970417', name: 'Maurya', sessionToken: 'bnf_tok_session_1');
      await Future<void>.delayed(const Duration(milliseconds: 50));

      final verified = _makeVerifiedItem('lr-persist-1', '29356');
      ctrl.addItemDirectly(verified);
      ctrl.updateItem(verified);
      await ctrl.flushCloudSync();

      expect(ctrl.items.length, 1);
      expect(ctrl.items.first.isVerified, isTrue);

      // 2. Logout clears in-memory items but preserves User A's scoped verified backup on disk
      ctrl.clearForLogout();
      await ctrl.clearUserCachesOnLogout(mobile: '8009970417');
      expect(ctrl.items, isEmpty);

      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString('bnf_active_batch_8009970417'), isNotNull);

      // 3. Another user (User B) logs in -> strict isolation, sees 0 of User A's verified LRs
      ctrl.setActiveUser('9111111111', name: 'Other User', sessionToken: 'bnf_tok_user_b');
      await Future<void>.delayed(const Duration(milliseconds: 50));
      expect(ctrl.items, isEmpty);

      // 4. User A logs back in (new controller simulating full app restart) -> verified LR restored!
      final restartedCtrl = BatchProcessingController(
        useGeminiBackend: true,
        loadSavedSessionOnInit: false,
        ocrService: _StubOcrService(),
      );
      addTearDown(restartedCtrl.dispose);

      restartedCtrl.setActiveUser('8009970417', name: 'Maurya', sessionToken: 'bnf_tok_session_2');
      await Future<void>.delayed(const Duration(milliseconds: 50));

      expect(restartedCtrl.items.length, 1);
      expect(restartedCtrl.items.first.id, 'lr-persist-1');
      expect(restartedCtrl.items.first.isVerified, isTrue);
      expect(restartedCtrl.items.first.resolveField('grno (*)'), '29356');
    });

    test('Unverified drafts are pruned on logout while verified LRs remain preserved', () async {
      final ctrl = BatchProcessingController(
        useGeminiBackend: true,
        loadSavedSessionOnInit: false,
        ocrService: _StubOcrService(),
      );
      addTearDown(ctrl.dispose);

      ctrl.setActiveUser('8009970417', name: 'Maurya', sessionToken: 'bnf_tok_1');
      await Future<void>.delayed(const Duration(milliseconds: 50));

      final verified = _makeVerifiedItem('lr-v1', '29356');
      final unverified = BatchItem(
        id: 'lr-u1',
        fileName: 'draft.pdf',
        imagePath: '/tmp/draft.pdf',
        status: BatchItemStatus.completed,
        createdAt: DateTime(2026, 12, 26, 11, 0),
        record: const {
          'grno (*)': '99999',
          'pending_verification': 'true',
          'is_verified': 'false',
        },
      );
      ctrl.addItemDirectly(verified);
      ctrl.addItemDirectly(unverified);
      await ctrl.flushCloudSync();

      ctrl.clearForLogout();
      await ctrl.clearUserCachesOnLogout(mobile: '8009970417');

      final prefs = await SharedPreferences.getInstance();
      final savedRaw = prefs.getString('bnf_active_batch_8009970417');
      expect(savedRaw, isNotNull);
      final savedList = jsonDecode(savedRaw!) as List<dynamic>;
      expect(savedList.length, 1);
      expect((savedList.first as Map)['id'], 'lr-v1');
    });

    test('Explicit local removal permanently removes verified LR from local scoped backup', () async {
      final ctrl = BatchProcessingController(
        useGeminiBackend: true,
        loadSavedSessionOnInit: false,
        ocrService: _StubOcrService(),
      );
      addTearDown(ctrl.dispose);

      ctrl.setActiveUser('8009970417', name: 'Maurya', sessionToken: 'bnf_tok_1');
      await Future<void>.delayed(const Duration(milliseconds: 50));

      final verified = _makeVerifiedItem('lr-del-1', '31001');
      ctrl.addItemDirectly(verified);
      await ctrl.flushCloudSync();
      expect(ctrl.items.length, 1);

      // Explicit removeItem deletes it and updates local cache
      ctrl.removeItem('lr-del-1');
      await Future<void>.delayed(const Duration(milliseconds: 50));
      expect(ctrl.items, isEmpty);

      // Re-login after logout must NOT resurrect the explicitly deleted LR
      ctrl.clearForLogout();
      await ctrl.clearUserCachesOnLogout(mobile: '8009970417');
      ctrl.setActiveUser('8009970417', name: 'Maurya', sessionToken: 'bnf_tok_2');
      await Future<void>.delayed(const Duration(milliseconds: 50));
      expect(ctrl.items, isEmpty);
    });

    testWidgets('LoginScreen persists bnf_user_token BEFORE setActiveUser triggers cloud hydration with Bearer token', (tester) async {
      final prevHttpOverrides = HttpOverrides.current;
      HttpOverrides.global = null;
      addTearDown(() => HttpOverrides.global = prevHttpOverrides);

      // Spin up a real local loopback HTTP server inside runAsync so socket I/O runs in the real async zone
      HttpServer? server;
      String? capturedAuthHeader;

      await tester.runAsync(() async {
        server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
        server!.listen((HttpRequest req) async {
          if (req.uri.path == '/api/user-cloud-storage') {
            capturedAuthHeader = req.headers.value('authorization');
            req.response
              ..statusCode = 200
              ..headers.contentType = ContentType.json
              ..write(jsonEncode({
                'success': true,
                'data': {
                  'user_mobile': '8009970417',
                  'user_id': '7d6f2e74',
                  'active_batch': [_makeVerifiedItem('lr-cloud-1', '32602').toCloudDoc()],
                  'uploaded_lrs': [],
                  'generated_excels': [],
                  'dismissed_uploads': [],
                },
              }));
            await req.response.close();
            return;
          }
          req.response
            ..statusCode = 200
            ..headers.contentType = ContentType.json
            ..write(jsonEncode({'success': true}));
          await req.response.close();
        });
      });

      final mockGemini = _MockLoginGeminiService(
        issuedToken: 'bnf_fresh_login_tok_999',
        customServerUrl: 'http://127.0.0.1:${server!.port}',
      );
      final ctrl = BatchProcessingController(
        geminiService: mockGemini,
        useGeminiBackend: true,
        loadSavedSessionOnInit: false,
        ocrService: _StubOcrService(),
      );
      addTearDown(ctrl.dispose);

      try {
        await tester.runAsync(() async {
          await tester.pumpWidget(MaterialApp(home: LoginScreen(controller: ctrl)));
          await tester.pump();

          // Fill Name & Mobile and tap Login & Continue
          final fields = find.byType(TextField);
          await tester.enterText(fields.at(0), 'Maurya');
          await tester.enterText(fields.at(1), '8009970417');
          await tester.tap(find.text('Login & Continue'));
          await tester.pump();

          // Wait for login + cloud hydration against loopback server
          for (var i = 0; i < 40 && (capturedAuthHeader == null || ctrl.items.isEmpty); i++) {
            await Future<void>.delayed(const Duration(milliseconds: 50));
          }
          await tester.pump();
        });
      } finally {
        await tester.runAsync(() async {
          await server?.close(force: true);
        });
        HttpOverrides.global = prevHttpOverrides;
      }

      // Advance route transition animation so HomeScreen finishes mounting cleanly
      await tester.pumpAndSettle();

      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString('bnf_user_token'), equals('bnf_fresh_login_tok_999'));
      expect(capturedAuthHeader, equals('Bearer bnf_fresh_login_tok_999'));
      expect(ctrl.items.any((i) => i.id == 'lr-cloud-1' && i.isVerified), isTrue);
      expect(find.byType(HomeScreen), findsOneWidget);

      // Drain all sequential HomeScreen MasterDataService 4s HTTP timeout timers in FakeAsync
      for (var i = 0; i < 6; i++) {
        await tester.pump(const Duration(seconds: 5));
      }
    });
  });
}
