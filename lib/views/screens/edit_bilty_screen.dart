import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../../models/batch_item.dart';
import '../../services/app_config_service.dart';
import '../../services/master_data_service.dart';
import '../../state/batch_controller.dart';
import '../widgets/billing_image_viewer.dart';
import '../widgets/date_picker_field_helper.dart';
import '../widgets/inline_searchable_dropdown_field.dart';
import '../widgets/multi_lr_switcher_bar.dart';
import '../widgets/step_indicator_bar.dart';
import 'batch_queue_screen.dart';
import 'customization_driver_screen.dart';
import 'excel_preview_screen.dart';

/// Screen 4 & 5: Verify & Edit (Multi-Tab Form)
/// Matches Web Step 2 (Verify & Edit LR Data):
/// - 4 Segmented Tabs: Basic Details, Consignor / Consignee, Cargo Details, Other Details
/// - Only missing mandatory fields highlight in red; optional fields never highlight in red
/// - Real-time removal of red styling as user enters valid data
/// - "Mandatory Fields Incomplete" numbered modal on Next/Verify
/// - Aliases support for pmark, oamount defaults to 0.00
class EditBiltyScreen extends StatefulWidget {
  final BatchItem item;
  final BatchProcessingController controller;
  final int initialTab;
  final String? initialTargetField;
  final VoidCallback? onVerified;

  const EditBiltyScreen({
    super.key,
    required this.item,
    required this.controller,
    this.initialTab = 0,
    this.initialTargetField,
    this.onVerified,
  });

  @override
  State<EditBiltyScreen> createState() => _EditBiltyScreenState();
}

class _EditBiltyScreenState extends State<EditBiltyScreen> with SingleTickerProviderStateMixin {
  late final TabController _tabController;
  final Map<String, TextEditingController> _fieldControllers = {};
  final Map<String, FocusNode> _fieldFocusNodes = {};
  final Map<String, GlobalKey> _fieldGlobalKeys = {};
  late BatchItem _currentItem;
  String _prevMirrorGrdt = '';
  String _prevMirrorOrg = '';
  String _prevMirrorDest = '';
  final Map<String, String> _prevPartyNames = {};
  final Map<String, String> _prevAutoFilledGst = {};
  bool _suppressAutoCalcListeners = false;
  bool _loadingDateManual = false;
  bool _transitDaysManual = false;
  bool _expectedDeliveryManual = false;
  late Map<String, dynamic> _ewbEnrichment;
  late List<String> _ewbManualFields;
  List<Map<String, dynamic>> _ewbItems = [];
  final List<_EwbRowControllers> _ewbRowControllers = [];
  final Set<int> _ewbRowInFlight = {};
  bool _valgoodsManual = false;
  final Map<String, String> _lastControllerTexts = {};

  // 4 Tabs matching Web Version
  final List<String> _basicKeys = [
    'grno (*)',
    'grdt *',
    'Customer Name *',
    'orgrefcode',
    'destrefcode',
    'PickupPoint',
    'DeliveryPoint',
    'Vehicle No *',
    'Vehicle Type *',
    'ewaybilldt',
  ];

  final List<String> _partyKeys = [
    'cngr *',
    'cngrgstno *',
    'cnge *',
    'cngegstno *',
    'Reference',
    'ShipmentNo',
  ];

  final List<String> _cargoKeys = [
    'goods',
    'bookedpckgs',
    'packing',
    'bookedaweight',
    'bookedcweight',
    'pmark',
    'Loading Start date *',
    'LoadingTime',
    'OrderNo',
    'OrderDate',
  ];

  final List<String> _otherKeys = [
    'productcode',
    'ewaybillno',
    'Valid Upto',
    'invoiceno',
    'invoiedt',
    'valgoods',
    'grtype',
    'oamount',
    'ExpectedDeliveryDate',
    'Transit Days',
  ];

  void _disposeEwbRowControllers() {
    for (final c in _ewbRowControllers) {
      c.dispose();
    }
    _ewbRowControllers.clear();
  }

  void _rebuildEwbRowControllers() {
    _disposeEwbRowControllers();
    for (final row in _ewbItems) {
      _ewbRowControllers.add(_EwbRowControllers.fromMap(row));
    }
  }

  void _syncEwbStateFromItem(BatchItem item) {
    _ewbEnrichment = BatchItem.normalizeEwbEnrichment(
      item.ewaybillEnrichment,
      record: item.record,
      ocrEngine: item.ocrEngine,
    );
    _ewbManualFields = List<String>.from(item.ewaybillManualFields);
    final rawItems = _ewbEnrichment['ewaybill_items'];
    if (rawItems is List && rawItems.isNotEmpty) {
      _ewbItems = rawItems
          .map((e) => e is Map ? Map<String, dynamic>.from(e) : <String, dynamic>{})
          .toList();
    } else {
      _ewbItems = [];
    }
    _rebuildEwbRowControllers();
  }

  List<String> get _activeEwbUpdatedFields {
    final raw = _ewbEnrichment['updated_fields'];
    if (raw is List) {
      return raw.map((e) => e.toString()).toList();
    }
    return const [];
  }

  bool get _hasAnyEwbGreenHighlight {
    if (_activeEwbUpdatedFields.isNotEmpty) return true;
    return _ewbItems.any((r) {
      final uf = r['updated_fields'];
      return uf is List && uf.isNotEmpty;
    });
  }

  bool _isFieldEwbHighlighted(String key) {
    return _activeEwbUpdatedFields.contains(key);
  }

  void _handleControllerTextChangedForEwb(String key) {
    final cur = _fieldControllers[key]?.text ?? '';
    final prev = _lastControllerTexts[key] ?? '';
    if (cur == prev) return;
    _lastControllerTexts[key] = cur;
    if (_suppressAutoCalcListeners) return;

    if (key == 'valgoods') {
      _valgoodsManual = true;
    }

    if (key == 'ewaybillno') {
      final trimmed = cur.trim();
      final prevEwb = (_ewbEnrichment['ewaybill_no'] ?? '').toString().trim();
      if (trimmed == prevEwb) return;
      final nextStatus = trimmed.isEmpty ? 'missing_number' : 'refresh_required';
      final prevOcrVals = <String, String>{};
      if (_ewbEnrichment['ocr_field_values'] is Map) {
        (_ewbEnrichment['ocr_field_values'] as Map).forEach((k, v) {
          if (k != null && v != null) prevOcrVals[k.toString().trim()] = v.toString().trim();
        });
      }
      _ewbEnrichment = {
        'status': nextStatus,
        'message': BatchItem.ewbStatusMeta[nextStatus]!['message']!,
        'ewaybill_no': trimmed,
        'updated_fields': <String>[],
        'api_field_values': <String, String>{},
        'ocr_field_values': prevOcrVals,
        'ewaybill_items': _ewbItems,
        'checked_at': null,
      };
      _ewbManualFields = <String>[];
      return;
    }

    final isHighlighted = _isFieldEwbHighlighted(key);
    if (!isHighlighted && !BatchItem.sharedEwbLrKeys.contains(key)) return;
    final apiVals = _ewbEnrichment['api_field_values'];
    final baselineRaw = (isHighlighted && apiVals is Map && apiVals.containsKey(key))
        ? apiVals[key]?.toString()
        : _currentItem.record[key];
    final normNew = BatchItem.normalizeEwbCompareValue(cur);
    final normBase = BatchItem.normalizeEwbCompareValue(baselineRaw);
    if (normNew != normBase) {
      if (isHighlighted) {
        final nextUpdated = _activeEwbUpdatedFields.where((k) => k != key).toList();
        _ewbEnrichment = Map<String, dynamic>.from(_ewbEnrichment)
          ..['updated_fields'] = nextUpdated;
      }
      if (!_ewbManualFields.contains(key)) {
        _ewbManualFields.add(key);
      }
    }
  }

  void _syncEwbRowsToSummaryState({
    bool recomputeValgoods = false,
    bool forceValgoods = false,
  }) {
    final nonEmpty = _ewbItems.where(BatchItem.isEwbRowNonEmpty).toList();
    String joinCol(String Function(Map<String, dynamic>) pick) =>
        nonEmpty.map(pick).where((s) => s.trim().isNotEmpty).join(', ');

    final ewbCsv = joinCol((r) => (r['ewaybill_no'] ?? '').toString().trim());
    final invNoCsv = joinCol((r) => (r['invoice_no'] ?? '').toString().trim());
    final invDtCsv = joinCol((r) => BatchItem.sanitizeDate((r['invoice_date'] ?? '').toString()));
    final validUptoCsv = joinCol((r) => BatchItem.sanitizeEwbValidUpto((r['valid_upto'] ?? '').toString()));

    _setControllerTextSilently('ewaybillno', ewbCsv);
    _setControllerTextSilently('invoiceno', invNoCsv);
    _setControllerTextSilently('invoiedt', invDtCsv);
    _setControllerTextSilently('Valid Upto', validUptoCsv);

    final aggUpdated = <String>{..._activeEwbUpdatedFields};
    const rowToSummaryKey = <String, String>{
      'ewaybill_no': 'ewaybillno',
      'invoice_no': 'invoiceno',
      'invoice_date': 'invoiedt',
      'valid_upto': 'Valid Upto',
    };
    for (final entry in rowToSummaryKey.entries) {
      final anyRowHas = nonEmpty.any((r) {
        final uf = r['updated_fields'];
        return uf is List && uf.contains(entry.key);
      });
      if (anyRowHas) {
        aggUpdated.add(entry.value);
      } else {
        aggUpdated.remove(entry.value);
      }
    }

    if (recomputeValgoods) {
      final hasFailedRow = nonEmpty.any(
        (r) => BatchItem.ewbRetryableRowStatuses.contains((r['status'] ?? '').toString().trim()),
      );
      final existingVal = (_fieldControllers['valgoods']?.text ?? '').trim();
      final computedTotal = BatchItem.computeItemsTotalValgoods(nonEmpty);
      final shouldClearSingle = forceValgoods && computedTotal.isEmpty && (!hasFailedRow || _ewbItems.length <= 1);
      if (!_valgoodsManual &&
          ((computedTotal.isNotEmpty && (!hasFailedRow || existingVal.isEmpty || forceValgoods)) || shouldClearSingle)) {
        _setControllerTextSilently('valgoods', computedTotal);
        final anyVgApi = nonEmpty.any((r) {
          final uf = r['updated_fields'];
          return uf is List && uf.contains('invoice_value');
        });
        if (computedTotal.isNotEmpty && anyVgApi && !hasFailedRow) {
          aggUpdated.add('valgoods');
        } else if (!anyVgApi || computedTotal.isEmpty) {
          aggUpdated.remove('valgoods');
        }
      }
    }

    _ewbEnrichment = Map<String, dynamic>.from(_ewbEnrichment)
      ..['ewaybill_no'] = ewbCsv
      ..['updated_fields'] = aggUpdated.toList()
      ..['ewaybill_items'] = _ewbItems;

    _recomputeExpectedDeliveryFromForm(fromBaseOrEwb: true);
  }

  Map<String, String> _recomputeAggregateEwbStatus(List<Map<String, dynamic>> items) {
    final withEwb = items
        .where((r) => (r['ewaybill_no'] ?? '').toString().trim().isNotEmpty)
        .toList();
    if (withEwb.isEmpty) {
      return {
        'status': 'missing_number',
        'message': BatchItem.ewbStatusMeta['missing_number']!['message']!,
      };
    }
    final okStatuses = {'success', 'partial_success', 'verified'};
    final successCount = withEwb
        .where((r) => okStatuses.contains((r['status'] ?? '').toString().trim()))
        .length;
    final failedCount = withEwb.where((r) {
      final st = (r['status'] ?? '').toString().trim();
      return BatchItem.ewbRetryableRowStatuses.contains(st) || st == 'invalid_number';
    }).length;
    if (withEwb.length == 1) {
      final onlySt = (withEwb.first['status'] ?? 'pending').toString().trim();
      final onlyMsg = (withEwb.first['message'] ?? '').toString().trim();
      return {
        'status': onlySt,
        'message': onlyMsg.isNotEmpty
            ? onlyMsg
            : (BatchItem.ewbStatusMeta[onlySt]?['message'] ?? 'Pending'),
      };
    }
    if (successCount == withEwb.length) {
      return {
        'status': 'success',
        'message': '$successCount of ${withEwb.length} E-Way Bills updated',
      };
    }
    if (successCount > 0) {
      return {
        'status': 'partial_success',
        'message': '$successCount of ${withEwb.length} E-Way Bills updated'
            '${failedCount > 0 ? ' ($failedCount failed)' : ''}',
      };
    }
    if (failedCount > 0) {
      final firstFail = withEwb.firstWhere((r) {
        final st = (r['status'] ?? '').toString().trim();
        return BatchItem.ewbRetryableRowStatuses.contains(st) || st == 'invalid_number';
      });
      final failSt = (firstFail['status'] ?? 'server_error').toString().trim();
      final failMsg = (firstFail['message'] ?? '').toString().trim();
      return {
        'status': failSt,
        'message': failMsg.isNotEmpty
            ? failMsg
            : (BatchItem.ewbStatusMeta[failSt]?['message'] ?? 'E-Way Bill lookup failed'),
      };
    }
    return {
      'status': 'refresh_required',
      'message': BatchItem.ewbStatusMeta['refresh_required']!['message']!,
    };
  }

  void _onEwbRowFieldChanged(
    int idx,
    String rowKey,
    String newVal,
  ) {
    if (_suppressAutoCalcListeners || idx < 0 || idx >= _ewbItems.length) return;
    final row = _ewbItems[idx];
    row[rowKey] = newVal;

    if (rowKey == 'invoice_value') {
      _valgoodsManual = false;
    }

    if (rowKey == 'ewaybill_no') {
      final trimmed = newVal.trim();
      final apiVals = row['api_field_values'];
      final prevEwb = apiVals is Map ? (apiVals['ewaybill_no'] ?? '').toString().trim() : '';
      if (trimmed.isEmpty) {
        final st = _currentItem.ocrEngine == 'ml_fallback' ? 'offline' : 'missing_number';
        row['retry_count'] = 0;
        row['status'] = st;
        row['message'] = BatchItem.ewbStatusMeta[st]?['message'] ?? 'Pending';
        row['updated_fields'] = <String>[];
      } else if (trimmed != prevEwb) {
        final st = _currentItem.ocrEngine == 'ml_fallback' ? 'offline' : 'refresh_required';
        final prevAttempts = BatchItem.getEwbRowRetryCount(row, overrideEwb: trimmed);
        row['retry_count'] = prevAttempts;
        row['status'] = st;
        final baseMsg = BatchItem.ewbStatusMeta[st]?['message'] ?? 'E-Way Bill details require refresh';
        row['message'] = BatchItem.formatEwbRetryStatusMsg(baseMsg, prevAttempts, st);
        final uf = row['updated_fields'] is List ? List<String>.from(row['updated_fields'] as List) : <String>[];
        uf.remove('ewaybill_no');
        row['updated_fields'] = uf;
      }
      final agg = _recomputeAggregateEwbStatus(_ewbItems);
      final updatedAggFields = (_ewbItems.length == 1 && trimmed != prevEwb)
          ? <String>[]
          : _activeEwbUpdatedFields;
      _ewbEnrichment = Map<String, dynamic>.from(_ewbEnrichment)
        ..['status'] = agg['status']!
        ..['message'] = agg['message']!
        ..['updated_fields'] = updatedAggFields;
    } else if (rowKey.isNotEmpty) {
      final uf = row['updated_fields'] is List ? List<String>.from(row['updated_fields'] as List) : <String>[];
      if (uf.contains(rowKey)) {
        final apiVals = row['api_field_values'];
        final baseRaw = (apiVals is Map && apiVals.containsKey(rowKey))
            ? apiVals[rowKey]?.toString()
            : '';
        if (BatchItem.normalizeEwbCompareValue(newVal) !=
            BatchItem.normalizeEwbCompareValue(baseRaw)) {
          uf.remove(rowKey);
          row['updated_fields'] = uf;
          final mf = row['manual_fields'] is List ? List<String>.from(row['manual_fields'] as List) : <String>[];
          if (!mf.contains(rowKey)) mf.add(rowKey);
          row['manual_fields'] = mf;
        }
      }
    }

    setState(() {
      _syncEwbRowsToSummaryState(
        recomputeValgoods: rowKey == 'invoice_value',
        forceValgoods: rowKey == 'invoice_value',
      );
    });
  }

  void _recordEwbRowFailedAttempt(
    Map<String, dynamic> row,
    String rawEwb,
    int attempts,
    String status,
    String baseMsg,
  ) {
    final safeAttempts = attempts < 0 ? 0 : attempts;
    final map = BatchItem.normalizeRetryCountsMap(row['retry_counts_by_ewb']);
    if (rawEwb.isNotEmpty) map[rawEwb] = safeAttempts;
    row['retry_counts_by_ewb'] = map;
    row['retry_count'] = safeAttempts;
    row['status'] = status;
    row['message'] = BatchItem.formatEwbRetryStatusMsg(baseMsg, safeAttempts, status);
  }

  void _reconcileSharedEwbFieldsAfterRowFetch(
    Map<String, dynamic> targetRow,
    Map<String, dynamic> respMeta,
    Map<String, dynamic> mergedData,
  ) {
    const rowOnlyKeys = <String>{'ewaybillno', 'invoiceno', 'invoiedt', 'Valid Upto', 'valgoods'};
    final respApiValsRaw = respMeta['api_field_values'];
    final respApiVals = respApiValsRaw is Map
        ? respApiValsRaw.map((k, v) => MapEntry(k.toString(), v?.toString() ?? ''))
        : <String, String>{};
    final respUpdatedSet = respMeta['updated_fields'] is List
        ? (respMeta['updated_fields'] as List).map((e) => e.toString()).toSet()
        : <String>{};

    final targetSt = (targetRow['status'] ?? '').toString().trim();
    if (targetSt == 'success' || targetSt == 'partial_success' || targetSt == 'verified') {
      final tApi = targetRow['api_field_values'] is Map
          ? Map<String, String>.from(
              (targetRow['api_field_values'] as Map).map((k, v) => MapEntry(k.toString(), v?.toString() ?? '')),
            )
          : <String, String>{};
      for (final sk in BatchItem.sharedEwbLrKeys) {
        if ((tApi[sk] ?? '').trim().isEmpty && respUpdatedSet.contains(sk)) {
          final v = (respApiVals.containsKey(sk) ? respApiVals[sk] : (mergedData[sk] ?? '')).toString().trim();
          if (v.isNotEmpty) tApi[sk] = v;
        }
      }
      targetRow['api_field_values'] = tApi;
    }

    final candidateKeys = <String>{
      ...BatchItem.sharedEwbLrKeys,
      ...respUpdatedSet.where((k) => !rowOnlyKeys.contains(k)),
      ..._activeEwbUpdatedFields.where((k) => !rowOnlyKeys.contains(k)),
    };

    final okRows = _ewbItems.where((r) {
      final st = (r['status'] ?? '').toString().trim();
      return st == 'success' || st == 'partial_success' || st == 'verified';
    }).toList();
    bool rowHasShared(Map<String, dynamic> r) {
      final m = r['api_field_values'];
      if (m is! Map) return false;
      return BatchItem.sharedEwbLrKeys.any((sk) => (m[sk] ?? '').toString().trim().isNotEmpty);
    }

    final canUsePerRowConsensus =
        okRows.isNotEmpty && okRows.every((r) => identical(r, targetRow) || rowHasShared(r));

    final aggUpdated = <String>{..._activeEwbUpdatedFields};
    final nextApiVals = <String, String>{
      if (_ewbEnrichment['api_field_values'] is Map)
        ...(_ewbEnrichment['api_field_values'] as Map).map((k, v) => MapEntry(k.toString(), v?.toString() ?? '')),
    };
    final metaOcr = <String, String>{};
    if (_ewbEnrichment['ocr_field_values'] is Map) {
      (_ewbEnrichment['ocr_field_values'] as Map).forEach((k, v) {
        if (k != null && v != null) metaOcr[k.toString().trim()] = v.toString().trim();
      });
    }

    for (final fk in candidateKeys) {
      if (_ewbManualFields.contains(fk)) continue;

      if (canUsePerRowConsensus) {
        final vals = <String>[];
        for (final r in okRows) {
          final apiMap = r['api_field_values'];
          final v = apiMap is Map ? (apiMap[fk] ?? '').toString().trim() : '';
          if (v.isNotEmpty) vals.add(v);
        }
        if (vals.isEmpty) continue;
        final norms = vals
            .map((v) => BatchItem.normalizeEwbCompareValue(v).toUpperCase())
            .where((s) => s.isNotEmpty)
            .toSet();
        if (norms.length == 1) {
          final agreedVal = vals.first;
          _setControllerTextSilently(fk, agreedVal);
          _currentItem.record[fk] = agreedVal;
          _syncSharedFieldAliases(_currentItem.record, fk, agreedVal);
          nextApiVals[fk] = agreedVal;
          aggUpdated.add(fk);
        } else if (norms.length > 1) {
          if (metaOcr.containsKey(fk)) {
            final ocrRestore = metaOcr[fk] ?? '';
            _setControllerTextSilently(fk, ocrRestore);
            _currentItem.record[fk] = ocrRestore;
            _syncSharedFieldAliases(_currentItem.record, fk, ocrRestore);
          }
          aggUpdated.remove(fk);
          nextApiVals.remove(fk);
        }
        continue;
      }

      if (!respUpdatedSet.contains(fk)) continue;
      final incoming = (mergedData[fk] ?? '').toString().trim();
      if (incoming.isEmpty) continue;
      final curVal = (_fieldControllers[fk]?.text ?? _currentItem.record[fk] ?? '').trim();
      if (okRows.length <= 1 ||
          curVal.isEmpty ||
          BatchItem.normalizeEwbCompareValue(curVal) == BatchItem.normalizeEwbCompareValue(incoming)) {
        _setControllerTextSilently(fk, incoming);
        _currentItem.record[fk] = incoming;
        _syncSharedFieldAliases(_currentItem.record, fk, incoming);
        nextApiVals[fk] = respApiVals.containsKey(fk) ? respApiVals[fk]! : incoming;
        aggUpdated.add(fk);
      } else {
        if (metaOcr.containsKey(fk)) {
          final ocrRestore = metaOcr[fk] ?? '';
          _setControllerTextSilently(fk, ocrRestore);
          _currentItem.record[fk] = ocrRestore;
          _syncSharedFieldAliases(_currentItem.record, fk, ocrRestore);
        }
        aggUpdated.remove(fk);
        nextApiVals.remove(fk);
      }
    }

    _prevMirrorGrdt = (_fieldControllers['grdt *']?.text ?? '').trim();
    _prevMirrorOrg = (_fieldControllers['orgrefcode']?.text ?? '').trim();
    _prevMirrorDest = (_fieldControllers['destrefcode']?.text ?? '').trim();
    _ewbEnrichment = Map<String, dynamic>.from(_ewbEnrichment)
      ..['ocr_field_values'] = metaOcr
      ..['updated_fields'] = aggUpdated.toList()
      ..['api_field_values'] = nextApiVals;
  }

  Future<void> _fetchSingleEwbRow(int idx) async {
    if (idx < 0 || idx >= _ewbItems.length || _ewbRowInFlight.contains(idx)) return;
    final row = _ewbItems[idx];

    if (_currentItem.ocrEngine == 'ml_fallback') {
      setState(() {
        row['status'] = 'offline';
        row['message'] = BatchItem.ewbStatusMeta['offline']!['message']!;
      });
      return;
    }

    final rawEwb = (_ewbRowControllers[idx].ewbNo.text).trim();
    row['ewaybill_no'] = rawEwb;
    if (rawEwb.isEmpty) {
      setState(() {
        row['status'] = 'missing_number';
        row['message'] = BatchItem.ewbStatusMeta['missing_number']!['message']!;
      });
      return;
    }
    if (!RegExp(r'^\d{12}$').hasMatch(rawEwb)) {
      setState(() {
        row['status'] = 'invalid_number';
        row['message'] = BatchItem.ewbStatusMeta['invalid_number']!['message']!;
      });
      return;
    }

    final prevAttempts = BatchItem.getEwbRowRetryCount(row, overrideEwb: rawEwb);
    if (prevAttempts >= BatchItem.maxEwbRetryAttempts) {
      final st = (row['status'] ?? 'not_found').toString().trim();
      final baseMsg = (row['message'] ?? BatchItem.ewbStatusMeta[st]?['message'] ?? 'E-Way Bill lookup failed').toString();
      setState(() {
        row['retry_count'] = prevAttempts;
        row['message'] = BatchItem.formatEwbRetryStatusMsg(baseMsg, prevAttempts, st);
      });
      return;
    }

    setState(() {
      _ewbRowInFlight.add(idx);
      row['status'] = 'loading';
      row['message'] = 'Fetching details...';
    });

    try {
      final preOcrVals = <String, String>{};
      if (_ewbEnrichment['ocr_field_values'] is Map) {
        (_ewbEnrichment['ocr_field_values'] as Map).forEach((k, v) {
          if (k != null && v != null) preOcrVals[k.toString().trim()] = v.toString().trim();
        });
      }
      final preAggUpdated = _activeEwbUpdatedFields.toSet();
      for (final sk in BatchItem.sharedEwbLrKeys) {
        if (!preOcrVals.containsKey(sk) && !preAggUpdated.contains(sk)) {
          preOcrVals[sk] = (_fieldControllers[sk]?.text ?? _currentItem.record[sk] ?? '').trim();
        }
      }
      _ewbEnrichment = Map<String, dynamic>.from(_ewbEnrichment)..['ocr_field_values'] = preOcrVals;

      final rowSnapshot = Map<String, String>.from(_currentItem.record);
      for (final entry in _fieldControllers.entries) {
        rowSnapshot[entry.key] = entry.value.text.trim();
      }
      rowSnapshot['ewaybillno'] = rawEwb;
      rowSnapshot['invoiceno'] = _ewbRowControllers[idx].invoiceno.text.trim();
      rowSnapshot['invoiedt'] = _ewbRowControllers[idx].invoiedt.text.trim();
      rowSnapshot['Valid Upto'] = _ewbRowControllers[idx].validUpto.text.trim();
      rowSnapshot['validupto'] = _ewbRowControllers[idx].validUpto.text.trim();
      rowSnapshot['valgoods'] = _ewbRowControllers[idx].valgoods.text.trim();

      final rowManualFields = row['manual_fields'] is List
          ? List<String>.from(row['manual_fields'] as List)
          : <String>[];

      final payload = await widget.controller.geminiService.lookupEwaybillDetails(
        ewaybillNo: rawEwb,
        currentData: rowSnapshot,
        manualFields: rowManualFields,
        ocrFieldValues: preOcrVals,
        sessionToken: widget.controller.activeSessionToken ?? AppConfigService.instance.sessionToken,
      );
      if (!mounted) return;
      if (idx >= _ewbItems.length) return;
      final currentRowEwb = _ewbRowControllers[idx].ewbNo.text.trim();
      if (currentRowEwb != rawEwb) return;

      final respMeta = payload['ewaybill_enrichment'] is Map
          ? Map<String, dynamic>.from(payload['ewaybill_enrichment'] as Map)
          : <String, dynamic>{};
      final respItems = respMeta['ewaybill_items'] is List
          ? respMeta['ewaybill_items'] as List
          : const [];
      final respRowRaw = (respItems.isNotEmpty && respItems.first is Map)
          ? BatchItem.normalizeEwbItem(respItems.first, idx)
          : <String, dynamic>{};
      final mergedData = payload['data'] is Map
          ? Map<String, dynamic>.from(payload['data'] as Map)
          : <String, dynamic>{};

      final rowUpdated = respRowRaw['updated_fields'] is List
          ? List<String>.from(respRowRaw['updated_fields'] as List)
          : <String>[];

      setState(() {
        final nextStatus = (respRowRaw['status'] ?? respMeta['status'] ?? 'success').toString();
        final nextMsg = (respRowRaw['message'] ?? respMeta['message'] ?? BatchItem.ewbStatusMeta[nextStatus]?['message'] ?? 'Details fetched successfully').toString();
        final isOkStatus = nextStatus == 'success' || nextStatus == 'partial_success' || nextStatus == 'verified';
        if (isOkStatus) {
          final map = BatchItem.normalizeRetryCountsMap(row['retry_counts_by_ewb']);
          map.remove(rawEwb);
          row['retry_counts_by_ewb'] = map;
          row['retry_count'] = 0;
          row['status'] = nextStatus;
          row['message'] = nextMsg;
          row['api_field_values'] = <String, String>{
            if (respRowRaw['api_field_values'] is Map)
              ...(respRowRaw['api_field_values'] as Map).map((k, v) => MapEntry(k.toString(), v.toString())),
          };
        } else if (nextStatus == 'session_expired') {
          row['api_field_values'] = <String, String>{};
          row['status'] = 'session_expired';
          row['message'] = 'Login session expired. Please log in again.';
        } else {
          row['api_field_values'] = <String, String>{};
          _recordEwbRowFailedAttempt(row, rawEwb, prevAttempts + 1, nextStatus, nextMsg);
        }
        row['ewaybill_no'] = (respRowRaw['ewaybill_no'] ?? rawEwb).toString().trim();
        row['invoice_no'] = (respRowRaw['invoice_no'] ?? mergedData['invoiceno'] ?? row['invoice_no'] ?? '').toString().trim();
        row['invoice_date'] = BatchItem.sanitizeDate((respRowRaw['invoice_date'] ?? mergedData['invoiedt'] ?? row['invoice_date'] ?? '').toString());
        row['valid_upto'] = BatchItem.sanitizeEwbValidUpto((respRowRaw['valid_upto'] ?? mergedData['Valid Upto'] ?? row['valid_upto'] ?? '').toString());
        row['invoice_value'] = (respRowRaw['invoice_value'] ?? mergedData['valgoods'] ?? row['invoice_value'] ?? '').toString().trim();
        row['updated_fields'] = rowUpdated;
        row['checked_at'] = (respRowRaw['checked_at'] ?? respMeta['checked_at'])?.toString();

        _ewbRowControllers[idx].syncFromMap(row);

        if (isOkStatus) {
          _reconcileSharedEwbFieldsAfterRowFetch(row, respMeta, mergedData);
        }

        _syncEwbRowsToSummaryState(recomputeValgoods: true);
        final agg = _recomputeAggregateEwbStatus(_ewbItems);
        _ewbEnrichment = Map<String, dynamic>.from(_ewbEnrichment)
          ..['status'] = agg['status']!
          ..['message'] = agg['message']!
          ..['ewaybill_items'] = _ewbItems;
      });
    } catch (_) {
      if (!mounted || idx >= _ewbItems.length) return;
      setState(() {
        row['api_field_values'] = <String, String>{};
        _recordEwbRowFailedAttempt(
          row,
          rawEwb,
          prevAttempts + 1,
          'network_error',
          BatchItem.ewbStatusMeta['network_error']!['message']!,
        );
        final agg = _recomputeAggregateEwbStatus(_ewbItems);
        _ewbEnrichment = Map<String, dynamic>.from(_ewbEnrichment)
          ..['status'] = agg['status']!
          ..['message'] = agg['message']!
          ..['ewaybill_items'] = _ewbItems;
      });
    } finally {
      _ewbRowInFlight.remove(idx);
      if (mounted) setState(() {});
    }
  }

  ({Color bg, Color border, Color fg, IconData icon}) _statusVisualsForEwb(String status) {
    final tone = BatchItem.ewbStatusMeta[status]?['tone'] ?? 'grey';

    switch (tone) {
      case 'blue':
        return (
          bg: const Color(0xFFF0F9FF),
          border: const Color(0xFFBAE6FD),
          fg: const Color(0xFF0369A1),
          icon: Icons.sync,
        );
      case 'green':
        return (
          bg: const Color(0xFFECFDF5),
          border: const Color(0xFFA7F3D0),
          fg: const Color(0xFF047857),
          icon: Icons.check_circle_outline,
        );
      case 'red':
        return (
          bg: const Color(0xFFFEF2F2),
          border: const Color(0xFFFECACA),
          fg: const Color(0xFFB91C1C),
          icon: Icons.error_outline,
        );
      case 'amber':
        return (
          bg: const Color(0xFFFFFBEB),
          border: const Color(0xFFFDE68A),
          fg: const Color(0xFF92400E),
          icon: Icons.warning_amber_rounded,
        );
      default:
        return (
          bg: const Color(0xFFF8FAFC),
          border: const Color(0xFFE2E8F0),
          fg: const Color(0xFF475569),
          icon: Icons.info_outline,
        );
    }
  }

  Widget _buildEwaybillStatusWidget() {
    final status = (_ewbEnrichment['status'] ?? 'missing_number').toString();
    final msg = (_ewbEnrichment['message'] ?? BatchItem.ewbStatusMeta[status]?['message'] ?? '').toString();
    final visuals = _statusVisualsForEwb(status);

    return Container(
      key: const Key('ewaybill_status_box'),
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
      decoration: BoxDecoration(
        color: visuals.bg,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: visuals.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          const Text(
            'E-Way Bill Status',
            style: TextStyle(fontSize: 10, fontWeight: FontWeight.w600, color: Color(0xFF64748B)),
          ),
          const SizedBox(height: 3),
          Row(
            children: [
              Icon(visuals.icon, size: 15, color: visuals.fg),
              const SizedBox(width: 6),
              Expanded(
                child: Text(
                  msg,
                  style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: visuals.fg),
                  softWrap: true,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  @override
  void initState() {
    super.initState();
    _currentItem = widget.item;
    _syncEwbStateFromItem(_currentItem);
    _loadingDateManual = _currentItem.record['_loading_date_manual'] == 'true';
    _transitDaysManual = _currentItem.record['_transit_days_manual'] == 'true';
    _expectedDeliveryManual = _currentItem.record['_expected_delivery_manual'] == 'true';
    final startTab = widget.initialTab.clamp(0, 3);
    _tabController = TabController(length: 4, vsync: this, initialIndex: startTab);
    _tabController.addListener(() {
      if (mounted) setState(() {});
    });

    final allKeys = {..._basicKeys, ..._partyKeys, ..._cargoKeys, ..._otherKeys};
    for (final key in allKeys) {
      String val = _currentItem.resolveField(key);
      if (key == 'packing') {
        val = 'Box';
      }
      if (key == 'oamount') {
        if (val.isEmpty || val == '0') val = '0.00';
      }
      if (key == 'cngrgstno *' || key == 'cngegstno *') {
        val = val.replaceAll(RegExp(r'\s+'), '').toUpperCase();
      }
      if (key == 'freight  *' || key == 'freight') {
        if (val == '0' || val == '0.00' || val == '0.0') val = '';
      }
      if (key == 'productcode') {
        const prodTypeOptions = {'Surface-FTL', 'Surface-PTL', 'Global-TT', 'Global-MT', 'AIR'};
        if (prodTypeOptions.contains(val)) val = '';
      }
      if (key == 'goods' && val.isNotEmpty && MasterDataService.instance.goodsList.isNotEmpty) {
        final isManualGoods = _currentItem.record['_goods_manual'] == 'true' || _currentItem.record['is_verified'] == 'true';
        final matched = MasterDataService.instance.matchValidGoods(val);
        if (matched != null && matched.isNotEmpty) {
          val = matched;
        } else if (!isManualGoods) {
          val = '';
        }
      }
      if (key == 'Valid Upto') {
        val = BatchItem.sanitizeEwbValidUptoOrList(val);
      }
      if (key == 'LoadingTime' && val.isEmpty) {
        for (final ltKey in const ['LoadingTime', 'Loading Time', 'loading_time', 'loadingtime']) {
          final rawLt = (_currentItem.record[ltKey] ?? '').trim();
          if (rawLt.isNotEmpty &&
              !const {'none', 'null', 'nan', 'n/a', 'na', 'nil', '-', '--'}.contains(rawLt.toLowerCase())) {
            val = rawLt;
            break;
          }
        }
      }
      _fieldControllers[key] = TextEditingController(text: val);
      _lastControllerTexts[key] = val;
      _fieldFocusNodes[key] = FocusNode();
      _fieldGlobalKeys[key] = GlobalKey();
      _fieldControllers[key]!.addListener(() {
        _handleControllerTextChangedForEwb(key);
        if (mounted) setState(() {});
      });
      if (key == 'LoadingTime') {
        _fieldFocusNodes[key]!.addListener(() {
          if (!(_fieldFocusNodes[key]?.hasFocus ?? true)) {
            final c = _fieldControllers[key]!;
            final txt = c.text.trim();
            if (txt.isNotEmpty && BatchItem.parseStrictTime24h(txt) != null) {
              final norm = BatchItem.formatTime24h(txt);
              if (norm.isNotEmpty && c.text != norm) {
                c.value = TextEditingValue(
                  text: norm,
                  selection: TextSelection.collapsed(offset: norm.length),
                );
              }
            }
          }
        });
      }
    }

    _prevMirrorGrdt = (_fieldControllers['grdt *']?.text ?? '').trim();
    _prevMirrorOrg = (_fieldControllers['orgrefcode']?.text ?? '').trim();
    _prevMirrorDest = (_fieldControllers['destrefcode']?.text ?? '').trim();

    _bindMirrorDefault('grdt *', 'ewaybilldt', () => _prevMirrorGrdt, (v) => _prevMirrorGrdt = v);
    _bindMirrorDefault('orgrefcode', 'PickupPoint', () => _prevMirrorOrg, (v) => _prevMirrorOrg = v);
    _bindMirrorDefault('destrefcode', 'DeliveryPoint', () => _prevMirrorDest, (v) => _prevMirrorDest = v);

    _prevPartyNames['cngr *'] = (_fieldControllers['cngr *']?.text ?? '').trim();
    _prevPartyNames['cnge *'] = (_fieldControllers['cnge *']?.text ?? '').trim();
    _fieldControllers['cngr *']?.addListener(() => _autoFillGstFromParty('cngr *', 'cngrgstno *'));
    _fieldControllers['cnge *']?.addListener(() => _autoFillGstFromParty('cnge *', 'cngegstno *'));

    _bindDateAndDeliveryListeners();

    if (widget.initialTargetField != null) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        _scrollToAndFocusField(widget.initialTargetField!);
      });
    }

    // Pre-warm base64 decoding and pre-cache PDF preview pages immediately
    WidgetsBinding.instance.addPostFrameCallback((_) {
      BillingImageViewer.prewarm(
        widget.item,
        context,
        widget.controller.geminiService.serverUrl,
      );
    });
  }

  @override
  void dispose() {
    _tabController.dispose();
    _disposeEwbRowControllers();
    for (final c in _fieldControllers.values) {
      c.dispose();
    }
    for (final f in _fieldFocusNodes.values) {
      f.dispose();
    }
    super.dispose();
  }

  void _scrollToAndFocusField(String key) {
    final tabIndex = _getTabIndexForKey(key);
    final switchedTab = _tabController.index != tabIndex;
    if (switchedTab) {
      _tabController.animateTo(tabIndex);
    }
    Future<void>.delayed(Duration(milliseconds: switchedTab ? 320 : 0), () {
      if (!mounted) return;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted) return;
        final gKey = _fieldGlobalKeys[key];
        if (gKey?.currentContext != null) {
          Scrollable.ensureVisible(
            gKey!.currentContext!,
            duration: const Duration(milliseconds: 300),
            curve: Curves.easeInOut,
            alignment: 0.2,
          );
        }
        _fieldFocusNodes[key]?.requestFocus();
      });
    });
  }

  void _bindMirrorDefault(
    String sourceKey,
    String targetKey,
    String Function() getPrev,
    void Function(String) setPrev,
  ) {
    final srcCtrl = _fieldControllers[sourceKey];
    final tgtCtrl = _fieldControllers[targetKey];
    if (srcCtrl == null || tgtCtrl == null) return;
    srcCtrl.addListener(() {
      final newSrc = srcCtrl.text.trim();
      final curTgt = tgtCtrl.text.trim();
      final prev = getPrev();
      if (_suppressAutoCalcListeners) {
        setPrev(newSrc);
        return;
      }
      if (targetKey == 'ewaybilldt' && _isFieldEwbHighlighted('ewaybilldt')) {
        setPrev(newSrc);
        return;
      }
      if (curTgt.isEmpty || curTgt == prev) {
        if (tgtCtrl.text != srcCtrl.text) {
          tgtCtrl.text = srcCtrl.text;
        }
      }
      setPrev(newSrc);
    });
  }

  void _syncSharedFieldAliases(Map<String, String> target, String key, String textVal) {
    void syncIfPresent(List<String> primaryKeys, [List<String> optionalKeys = const []]) {
      for (final pk in primaryKeys) {
        target[pk] = textVal;
      }
      for (final ok in optionalKeys) {
        if (target.containsKey(ok)) {
          target[ok] = textVal;
        }
      }
    }

    if (key == 'orgrefcode') {
      syncIfPresent(const ['orgrefcode', 'Origen'], const ['org', 'from', 'origin']);
    } else if (key == 'destrefcode') {
      syncIfPresent(const ['destrefcode', 'Destination'], const ['dest', 'to', 'destination', 'deliveryat']);
    } else if (key == 'PickupPoint') {
      syncIfPresent(const ['PickupPoint'], const ['pickup_point', 'pickuppoint']);
    } else if (key == 'DeliveryPoint') {
      syncIfPresent(const ['DeliveryPoint'], const ['delivery_point', 'deliverypoint']);
    } else if (key == 'Vehicle No *') {
      syncIfPresent(const ['Vehicle No *', 'vehno'], const ['Vehicle No', 'vehicle_no', 'truckno']);
    }
  }

  void _autoFillGstFromParty(String nameKey, String gstKey) {
    final nameCtrl = _fieldControllers[nameKey];
    final gstCtrl = _fieldControllers[gstKey];
    if (nameCtrl == null || gstCtrl == null) return;
    if (_isFieldEwbHighlighted(gstKey)) return;

    final newName = nameCtrl.text.trim();
    final prevName = _prevPartyNames[nameKey] ?? '';
    if (newName == prevName) return; // Ignore selection/focus-only notifications
    _prevPartyNames[nameKey] = newName;

    final curGst = gstCtrl.text.trim();
    final prevAuto = _prevAutoFilledGst[gstKey] ?? '';
    if (curGst.isNotEmpty && curGst != prevAuto) return;

    if (newName.isEmpty) {
      if (prevAuto.isNotEmpty && curGst == prevAuto) {
        _setControllerTextSilently(gstKey, '');
        _prevAutoFilledGst[gstKey] = '';
      }
      return;
    }

    final matched = MasterDataService.instance.matchPartyGst(newName);
    if (matched != null && matched.isNotEmpty) {
      _setControllerTextSilently(gstKey, matched);
      _prevAutoFilledGst[gstKey] = matched;
    }
  }

  void _setControllerTextSilently(String key, String newText) {
    final ctrl = _fieldControllers[key];
    if (ctrl == null || ctrl.text == newText) return;
    _suppressAutoCalcListeners = true;
    try {
      ctrl.value = TextEditingValue(
        text: newText,
        selection: TextSelection.collapsed(offset: newText.length),
      );
      _lastControllerTexts[key] = newText;
    } finally {
      _suppressAutoCalcListeners = false;
    }
  }

  void _recomputeExpectedDeliveryFromForm({bool fromBaseOrEwb = false}) {
    if (_suppressAutoCalcListeners) return;
    final grdtCtrl = _fieldControllers['grdt *'];
    final validUptoCtrl = _fieldControllers['Valid Upto'];
    final loadingCtrl = _fieldControllers['Loading Start date *'];
    final transitCtrl = _fieldControllers['Transit Days'];
    final expCtrl = _fieldControllers['ExpectedDeliveryDate'];

    final validGrdt = BatchItem.sanitizeDate(grdtCtrl?.text ?? '');
    final validDates = BatchItem.parseValidDateList(validUptoCtrl?.text ?? '');

    if (fromBaseOrEwb && !_loadingDateManual && loadingCtrl != null) {
      _setControllerTextSilently('Loading Start date *', validGrdt);
    }

    if (fromBaseOrEwb && !_transitDaysManual && transitCtrl != null) {
      final d1 = BatchItem.parseValidDate(validGrdt);
      if (d1 != null && validDates.isNotEmpty) {
        int? maxDiff;
        for (final d2 in validDates) {
          final diff = d2.difference(d1).inDays;
          if (diff >= 0 && (maxDiff == null || diff > maxDiff)) {
            maxDiff = diff;
          }
        }
        if (maxDiff != null) {
          _setControllerTextSilently('Transit Days', maxDiff.toString());
        }
      }
    }

    if (!_expectedDeliveryManual && expCtrl != null) {
      final loadingValid = BatchItem.sanitizeDate(loadingCtrl?.text ?? '');
      final baseDt = loadingValid.isNotEmpty ? loadingValid : validGrdt;
      final tdVal = (transitCtrl?.text ?? '').trim();
      final nextExp = BatchItem.addDaysDdMmYyyy(baseDt, tdVal);
      _setControllerTextSilently('ExpectedDeliveryDate', nextExp);
    }
  }

  void _bindDateAndDeliveryListeners() {
    String prevLoading = _fieldControllers['Loading Start date *']?.text ?? '';
    String prevTransit = _fieldControllers['Transit Days']?.text ?? '';
    String prevExp = _fieldControllers['ExpectedDeliveryDate']?.text ?? '';
    String prevGrdt = _fieldControllers['grdt *']?.text ?? '';
    String prevValidUpto = _fieldControllers['Valid Upto']?.text ?? '';

    _fieldControllers['Loading Start date *']?.addListener(() {
      final cur = _fieldControllers['Loading Start date *']?.text ?? '';
      if (cur == prevLoading) return;
      prevLoading = cur;
      if (_suppressAutoCalcListeners) return;
      _loadingDateManual = true;
      _recomputeExpectedDeliveryFromForm();
    });

    _fieldControllers['Transit Days']?.addListener(() {
      final cur = _fieldControllers['Transit Days']?.text ?? '';
      if (cur == prevTransit) return;
      prevTransit = cur;
      if (_suppressAutoCalcListeners) return;
      _transitDaysManual = true;
      _recomputeExpectedDeliveryFromForm();
    });

    _fieldControllers['ExpectedDeliveryDate']?.addListener(() {
      final cur = _fieldControllers['ExpectedDeliveryDate']?.text ?? '';
      if (cur == prevExp) return;
      prevExp = cur;
      if (_suppressAutoCalcListeners) return;
      _expectedDeliveryManual = true;
    });

    _fieldControllers['grdt *']?.addListener(() {
      final cur = _fieldControllers['grdt *']?.text ?? '';
      if (cur == prevGrdt) return;
      prevGrdt = cur;
      if (_suppressAutoCalcListeners) return;
      _recomputeExpectedDeliveryFromForm(fromBaseOrEwb: true);
    });

    _fieldControllers['Valid Upto']?.addListener(() {
      final cur = _fieldControllers['Valid Upto']?.text ?? '';
      if (cur == prevValidUpto) return;
      prevValidUpto = cur;
      if (_suppressAutoCalcListeners) return;
      _recomputeExpectedDeliveryFromForm(fromBaseOrEwb: true);
    });
  }

  List<String> _masterOptionsForKey(String key) {
    final master = MasterDataService.instance;
    if (key == 'Customer Name *') return master.getCustomers();
    if (key == 'Vehicle Type *') return master.vehicleTypes;
    if (key == 'goods') return master.goodsList;
    return const [];
  }

  void _openImageViewer() {
    final list = widget.controller.items.isNotEmpty ? widget.controller.items : [_currentItem];
    final idx = list.indexWhere((i) => i.id == _currentItem.id);
    BillingImageViewer.show(
      context,
      items: list,
      initialIndex: idx >= 0 ? idx : 0,
      controller: widget.controller,
    );
  }

  BatchItem _collectUpdatedItem() {
    if (_ewbItems.isNotEmpty) {
      _syncEwbRowsToSummaryState(recomputeValgoods: false);
    }
    final updated = Map<String, String>.from(_currentItem.record);
    for (final entry in _fieldControllers.entries) {
      final textVal = entry.value.text.trim();
      updated[entry.key] = textVal;
      // Sync known aliases for consistency
      if (entry.key == 'cngrgstno *' || entry.key == 'cngegstno *') {
        final sanitized = textVal.replaceAll(RegExp(r'\s+'), '').toUpperCase();
        updated[entry.key] = sanitized;
        if (entry.key == 'cngrgstno *') {
          updated['cngrgstno'] = sanitized;
          updated['cngrgst'] = sanitized;
          updated['consignorgst'] = sanitized;
        } else {
          updated['cngegstno'] = sanitized;
          updated['cngegst'] = sanitized;
          updated['consigneegst'] = sanitized;
        }
      } else if (entry.key == 'freight  *' || entry.key == 'freight') {
        updated['freight  *'] = textVal;
        updated['freight'] = textVal;
      } else if (entry.key == 'grno (*)') {
        updated['LR No *'] = textVal;
        updated['grno'] = textVal;
        updated['lrno'] = textVal;
      } else if (entry.key == 'grdt *') {
        updated['grdt'] = textVal;
        updated['stockdt'] = textVal;
      } else if (entry.key == 'Customer Name *') {
        updated['Customer Name *'] = textVal;
        updated['Customer Name'] = textVal;
        updated['Customer'] = textVal;
        updated['customer'] = textVal;
        updated['customer_name'] = textVal;
        final existingDept = updated['Depatment Name'] ?? updated['department'] ?? '';
        if (existingDept.isNotEmpty &&
            !MasterDataService.instance.isDepartmentValid(existingDept, textVal)) {
          updated['Depatment Name'] = '';
          updated['department'] = '';
        }
      } else if (entry.key == 'orgrefcode' ||
          entry.key == 'destrefcode' ||
          entry.key == 'PickupPoint' ||
          entry.key == 'DeliveryPoint' ||
          entry.key == 'Vehicle No *') {
        _syncSharedFieldAliases(updated, entry.key, textVal);
      } else if (entry.key == 'ewaybilldt') {
        updated['ewaybilldt'] = textVal;
        updated['EwayBillDate'] = textVal;
        updated['ewaybilldate'] = textVal;
      } else if (entry.key == 'packing') {
        updated['packing'] = 'Box';
        updated['Packing'] = 'Box';
      } else if (entry.key == 'pmark') {
        updated['pmark'] = textVal;
        updated['Private Mark'] = textVal;
        updated['seal_no'] = textVal;
      } else if (entry.key == 'goods') {
        updated['goods'] = textVal;
        updated['Goods'] = textVal;
        if (textVal.isNotEmpty) {
          updated['_goods_manual'] = 'true';
        } else {
          updated.remove('_goods_manual');
        }
      } else if (entry.key == 'Vehicle Type *') {
        updated['Vehicle Type *'] = textVal;
        updated['VehicleTypeName'] = textVal;
        updated['Vehicle Type'] = textVal;
        updated['vehtype'] = textVal;
      } else if (entry.key == 'Driver Name *') {
        updated['driver_name'] = textVal;
      } else if (entry.key == 'Mobile no   *') {
        updated['mobile_no'] = textVal;
      } else if (entry.key == 'Liscense No *') {
        updated['license_no'] = textVal;
      } else if (entry.key == 'Valid Up to *') {
        updated['valid_up_to'] = textVal;
        updated['dl_valid_till'] = textVal;
      } else if (entry.key == 'Valid Upto') {
        final cleanEwbValid = BatchItem.sanitizeEwbValidUptoOrList(textVal);
        updated['Valid Upto'] = cleanEwbValid;
        updated['ValidUpto'] = cleanEwbValid;
        updated['validupto'] = cleanEwbValid;
        updated['ewb valid upto'] = cleanEwbValid;
        updated['ewb_valid_upto'] = cleanEwbValid;
      } else if (entry.key == 'bookedpckgs' || entry.key == 'pckgs') {
        updated['pckgs'] = textVal;
        updated['bookedpckgs'] = textVal;
        updated['stockpckgs'] = textVal;
        updated['stockpkgs'] = textVal;
      } else if (entry.key == 'bookedaweight' || entry.key == 'aweight') {
        updated['aweight'] = textVal;
        updated['bookedaweight'] = textVal;
        updated['stockaweight'] = textVal;
      } else if (entry.key == 'bookedcweight' || entry.key == 'cweight') {
        updated['cweight'] = textVal;
        updated['bookedcweight'] = textVal;
        updated['stockcweight'] = textVal;
      } else if (entry.key == 'oamount') {
        updated['oamount'] = textVal.isNotEmpty ? textVal : '0.00';
      } else if (entry.key == 'ShipmentNo') {
        updated['ShipmentNo'] = textVal;
        updated['Shipment No'] = textVal;
        updated['shipment_no'] = textVal;
      } else if (entry.key == 'Reference') {
        updated['Reference'] = textVal;
        updated['reference'] = textVal;
      } else if (entry.key == 'Loading Start date *') {
        final cleanLd = BatchItem.sanitizeDate(textVal);
        final finalLd = cleanLd.isNotEmpty ? cleanLd : textVal;
        updated['Loading Start date *'] = finalLd;
        updated['LoadingStartDate'] = finalLd;
        updated['loading_start_date'] = finalLd;
      } else if (entry.key == 'LoadingTime') {
        final parsedStrict = BatchItem.parseStrictTime24h(textVal);
        final finalLt = parsedStrict != null ? BatchItem.formatTime24h(textVal) : textVal;
        updated['LoadingTime'] = finalLt;
        updated['Loading Time'] = finalLt;
        updated['loading_time'] = finalLt;
        if (textVal.isNotEmpty || parsedStrict != null) {
          updated['_loading_time_manual'] = 'true';
        }
      } else if (entry.key == 'OrderNo') {
        updated['OrderNo'] = textVal;
        updated['Order No'] = textVal;
        updated['order_no'] = textVal;
      } else if (entry.key == 'OrderDate') {
        final cleanOd = BatchItem.sanitizeDate(textVal);
        final finalOd = cleanOd.isNotEmpty ? cleanOd : textVal;
        updated['OrderDate'] = finalOd;
        updated['Order Date'] = finalOd;
        updated['order_date'] = finalOd;
        updated['orderdt'] = finalOd;
      } else if (entry.key == 'Transit Days') {
        updated['Transit Days'] = textVal;
        updated['TransitDays'] = textVal;
        updated['transit_days'] = textVal;
      } else if (entry.key == 'ExpectedDeliveryDate') {
        final cleanEd = BatchItem.sanitizeDate(textVal);
        final finalEd = cleanEd.isNotEmpty ? cleanEd : textVal;
        updated['ExpectedDeliveryDate'] = finalEd;
        updated['Expected Delivery Date'] = finalEd;
        updated['expected_delivery_date'] = finalEd;
      }
    }

    if (_loadingDateManual) {
      updated['_loading_date_manual'] = 'true';
    } else {
      updated.remove('_loading_date_manual');
    }
    if (_transitDaysManual) {
      updated['_transit_days_manual'] = 'true';
    } else {
      updated.remove('_transit_days_manual');
    }
    if (_expectedDeliveryManual) {
      updated['_expected_delivery_manual'] = 'true';
    } else {
      updated.remove('_expected_delivery_manual');
    }
    bool changedExported = false;
    if (_currentItem.isExported) {
      for (final key in updated.keys) {
        if (key == 'is_exported' || key == 'exported_at') continue;
        if ((_currentItem.record[key] ?? '') != (updated[key] ?? '')) {
          changedExported = true;
          break;
        }
      }
      if (changedExported) {
        updated['is_exported'] = 'false';
        updated.remove('exported_at');
      }
    }
    final newItem = _currentItem.copyWith(
      record: updated,
      status: BatchItemStatus.completed,
      editedAt: changedExported ? DateTime.now() : _currentItem.editedAt,
      clearExportedAt: changedExported,
      ewaybillEnrichment: Map<String, dynamic>.from(_ewbEnrichment)
        ..['ewaybill_items'] = _ewbItems.map((e) => Map<String, dynamic>.from(e)).toList(),
      ewaybillManualFields: List<String>.from(_ewbManualFields),
    );
    widget.controller.updateItem(newItem);
    _currentItem = newItem;
    return newItem;
  }

  String _getTabNameForKey(String key) {
    if (_basicKeys.contains(key)) return 'Basic Details';
    if (_partyKeys.contains(key)) return 'Consignor / Consignee';
    if (_cargoKeys.contains(key)) return 'Cargo Details';
    if (_otherKeys.contains(key)) return 'Other Details';
    return 'Master Data & Driver';
  }

  int _getTabIndexForKey(String key) {
    if (_basicKeys.contains(key)) return 0;
    if (_partyKeys.contains(key)) return 1;
    if (_cargoKeys.contains(key)) return 2;
    if (_otherKeys.contains(key)) return 3;
    return 4;
  }

  // ignore: unused_element
  List<Map<String, String>> _getMissingMandatoryDetails() {
    final missing = <Map<String, String>>[];
    for (final key in BatchItem.mandatoryKeys) {
      final ctrl = _fieldControllers[key];
      final val = ctrl != null ? ctrl.text.trim() : _currentItem.resolveField(key);
      if (_isFieldInvalidOrEmpty(key, val)) {
        missing.add({
          'key': key,
          'label': _getFieldLabel(key),
          'tab': _getTabNameForKey(key),
          'tabIndex': _getTabIndexForKey(key).toString(),
        });
      }
    }
    return missing;
  }

  // ignore: unused_element
  void _showMandatoryIncompleteModal(List<Map<String, String>> missing) {
    showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        title: Row(
          children: const [
            Icon(Icons.warning_amber_rounded, color: Color(0xFFDC2626), size: 26),
            SizedBox(width: 8),
            Expanded(
              child: Text(
                'Mandatory Fields Incomplete',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold, color: Color(0xFF0F172A)),
              ),
            ),
          ],
        ),
        content: SizedBox(
          width: double.maxFinite,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                '${missing.length} mandatory field${missing.length == 1 ? '' : 's'} across the 4 tabs ${missing.length == 1 ? 'is' : 'are'} incomplete:',
                style: const TextStyle(fontSize: 13, color: Color(0xFF475569)),
              ),
              const SizedBox(height: 12),
              Flexible(
                child: ListView.builder(
                  shrinkWrap: true,
                  itemCount: missing.length,
                  itemBuilder: (context, idx) {
                    final item = missing[idx];
                    return InkWell(
                      onTap: () {
                        Navigator.of(ctx).pop();
                        final tabIndex = int.tryParse(item['tabIndex'] ?? '0') ?? 0;
                        final k = item['key'];
                        _tabController.animateTo(tabIndex);
                        if (k != null) {
                          _scrollToAndFocusField(k);
                        }
                      },
                      borderRadius: BorderRadius.circular(6),
                      child: Padding(
                        padding: const EdgeInsets.symmetric(vertical: 4, horizontal: 2),
                        child: Row(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              '${idx + 1}. ',
                              style: const TextStyle(fontSize: 12, fontWeight: FontWeight.bold, color: Color(0xFFDC2626)),
                            ),
                            Expanded(
                              child: RichText(
                                text: TextSpan(
                                  children: [
                                    TextSpan(
                                      text: item['label'],
                                      style: const TextStyle(fontSize: 12, fontWeight: FontWeight.bold, color: Color(0xFF0F172A)),
                                    ),
                                    TextSpan(
                                      text: ' (${item['tab']})',
                                      style: const TextStyle(fontSize: 11, color: Color(0xFF64748B)),
                                    ),
                                  ],
                                ),
                              ),
                            ),
                            const Icon(Icons.chevron_right, size: 16, color: Color(0xFF64748B)),
                          ],
                        ),
                      ),
                    );
                  },
                ),
              ),
            ],
          ),
        ),
        actions: [
          OutlinedButton(
            onPressed: () {
              Navigator.of(ctx).pop();
              final firstTab = int.tryParse(missing.first['tabIndex'] ?? '0') ?? 0;
              final firstKey = missing.first['key'];
              if (firstKey != null) {
                _scrollToAndFocusField(firstKey);
              } else {
                _tabController.animateTo(firstTab);
              }
            },
            style: OutlinedButton.styleFrom(
              foregroundColor: const Color(0xFF0284C7),
              side: const BorderSide(color: Color(0xFFBAE6FD)),
            ),
            child: const Text('Fix Fields'),
          ),
          FilledButton(
            onPressed: () {
              Navigator.of(ctx).pop();
              Navigator.of(context).push(
                MaterialPageRoute(
                  builder: (_) => BatchQueueScreen(
                    controller: widget.controller,
                  ),
                ),
              );
            },
            style: FilledButton.styleFrom(backgroundColor: const Color(0xFFDC2626)),
            child: const Text('Continue to LR List'),
          ),
        ],
      ),
    );
  }

  Future<void> _handleNextAction() async {
    final cngrGst = (_fieldControllers['cngrgstno *']?.text ?? '').replaceAll(RegExp(r'\s+'), '').toUpperCase();
    final cngeGst = (_fieldControllers['cngegstno *']?.text ?? '').replaceAll(RegExp(r'\s+'), '').toUpperCase();
    final gstPattern = RegExp(r'^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}[A-Z0-9]{1}[A-Z0-9]{1}$');
    if (cngrGst.isNotEmpty && !gstPattern.hasMatch(cngrGst)) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('Invalid Consignor GST Number. Must be 15 alphanumeric characters without spaces.'),
            backgroundColor: Color(0xFFDC2626),
            duration: Duration(seconds: 3),
            behavior: SnackBarBehavior.floating,
          ),
        );
      }
      _scrollToAndFocusField('cngrgstno *');
      return;
    }
    if (cngeGst.isNotEmpty && !gstPattern.hasMatch(cngeGst)) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('Invalid Consignee GST Number. Must be 15 alphanumeric characters without spaces.'),
            backgroundColor: Color(0xFFDC2626),
            duration: Duration(seconds: 3),
            behavior: SnackBarBehavior.floating,
          ),
        );
      }
      _scrollToAndFocusField('cngegstno *');
      return;
    }

    final ewbCtrl = _fieldControllers['Valid Upto'];
    if (ewbCtrl != null && ewbCtrl.text.trim().isNotEmpty) {
      final cleanEwb = BatchItem.sanitizeEwbValidUptoOrList(ewbCtrl.text);
      if (cleanEwb.isEmpty) {
        ewbCtrl.text = '';
      }
    }
    final updatedItem = _collectUpdatedItem();
    widget.controller.updateItem(updatedItem);
    if (_tabController.index < 3) {
      _tabController.animateTo(_tabController.index + 1);
    } else {
      // Advance to Screen 4b: Customization & Driver Details (Master Data) matching Web workflow
      final result = await Navigator.of(context).push<Map<String, dynamic>>(
        MaterialPageRoute(
          builder: (_) => CustomizationDriverScreen(
            item: updatedItem,
            controller: widget.controller,
          ),
        ),
      );
      if (result != null && mounted) {
        if (result['cancelled'] == true) {
          _applyCancelAndPop();
          return;
        }
        // Synchronize updatedItem from CustomizationDriverScreen back into edit form
        if (result['updatedItem'] is BatchItem) {
          final updatedItemReturned = result['updatedItem'] as BatchItem;
          _suppressAutoCalcListeners = true;
          try {
            setState(() {
              _currentItem = updatedItemReturned;
              _syncEwbStateFromItem(updatedItemReturned);
              _loadingDateManual = updatedItemReturned.record['_loading_date_manual'] == 'true';
              _transitDaysManual = updatedItemReturned.record['_transit_days_manual'] == 'true';
              _expectedDeliveryManual = updatedItemReturned.record['_expected_delivery_manual'] == 'true';
              for (final entry in _fieldControllers.entries) {
                if (updatedItemReturned.record.containsKey(entry.key)) {
                  entry.value.text = updatedItemReturned.record[entry.key] ?? '';
                }
                _lastControllerTexts[entry.key] = entry.value.text;
              }
            });
          } finally {
            _suppressAutoCalcListeners = false;
          }
        }

        final tabIndex = result['tabIndex'] as int? ?? 3;
        final targetKey = result['targetKey'] as String?;
        final label = result['label'] as String? ?? '';
        if (targetKey != null) {
          _scrollToAndFocusField(targetKey);
        } else {
          _tabController.animateTo(tabIndex);
        }
        if (label.isNotEmpty && mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(
              content: Text('Please enter mandatory field: $label'),
              backgroundColor: const Color(0xFFDC2626),
              duration: const Duration(seconds: 3),
              behavior: SnackBarBehavior.floating,
            ),
          );
        }
      }
    }
  }

  void _applyCancelAndPop() {
    if (widget.item.isVerified) {
      // Restore original verified item to discard any unsaved tab edits without marking cancelled/pending
      widget.controller.updateItem(widget.item);
    } else {
      final rec = Map<String, String>.from(widget.item.record);
      rec['is_cancelled'] = 'true';
      rec['pending_verification'] = 'true';
      widget.controller.updateItem(widget.item.copyWith(record: rec));
    }
    Navigator.of(context).pop();
  }

  Future<void> _handleCancelPressed() async {
    final shouldCancel = await showCancelVerificationConfirmation(context);
    if (shouldCancel && mounted) {
      _applyCancelAndPop();
    }
  }

  // ignore: unused_element
  void _proceedToDriverDetails() {
    _collectUpdatedItem();
    _tabController.animateTo(3);
  }

  @override
  Widget build(BuildContext context) {
    const brandNavy = Color(0xFF0F172A);
    const brandBlue = Color(0xFF0284C7);
    final file = File(widget.item.imagePath);

    final lrNoVal = _fieldControllers['grno (*)']?.text.trim() ?? '';
    final titleText = lrNoVal.isNotEmpty ? 'LR: $lrNoVal' : widget.item.fileName;

    const currentStep = 2; // Step 2: LR & Master Verification

    return Scaffold(
      resizeToAvoidBottomInset: false,
      backgroundColor: const Color(0xFFF8FAFC),
      appBar: AppBar(
        backgroundColor: Colors.white,
        elevation: 0.5,
        leading: IconButton(
          icon: const Icon(Icons.arrow_back, color: brandNavy),
          onPressed: _handleCancelPressed,
        ),
        title: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              _tabController.index == 3 ? 'Other Details' : 'Verify & Edit LR',
              style: const TextStyle(fontSize: 16, fontWeight: FontWeight.bold, color: brandNavy),
            ),
            Text(
              titleText,
              style: const TextStyle(fontSize: 11, color: Colors.blueGrey),
              overflow: TextOverflow.ellipsis,
            ),
          ],
        ),
        actions: const [],
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(88),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              // Operation / Action buttons placed directly below page title
              Container(
                color: Colors.white,
                padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 4),
                child: Row(
                  children: [
                    OutlinedButton.icon(
                      onPressed: () {
                        Navigator.of(context).push(
                          MaterialPageRoute(
                            builder: (_) => ExcelPreviewScreen(controller: widget.controller, initialTab: 1),
                          ),
                        );
                      },
                      icon: const Icon(Icons.history_outlined, size: 14, color: brandNavy),
                      label: const Text('History', style: TextStyle(fontSize: 11, fontWeight: FontWeight.bold, color: brandNavy)),
                      style: OutlinedButton.styleFrom(
                        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                        side: const BorderSide(color: Color(0xFFCBD5E1)),
                        backgroundColor: const Color(0xFFF1F5F9),
                        minimumSize: const Size(0, 30),
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                      ),
                    ),
                  ],
                ),
              ),
              Container(
                color: Colors.white,
                child: TabBar(
                  controller: _tabController,
                  isScrollable: true,
                  labelColor: brandBlue,
                  unselectedLabelColor: const Color(0xFF64748B),
                  indicatorColor: brandBlue,
                  indicatorWeight: 3,
                  labelStyle: const TextStyle(fontWeight: FontWeight.bold, fontSize: 13),
                  unselectedLabelStyle: const TextStyle(fontWeight: FontWeight.w500, fontSize: 13),
                  tabs: const [
                    Tab(text: 'Basic Details'),
                    Tab(text: 'Consignor / Consignee'),
                    Tab(text: 'Cargo Details'),
                    Tab(text: 'Other Details'),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
      body: Column(
        children: [
          MultiLrSwitcherBar(
            currentItem: _currentItem,
            controller: widget.controller,
            onSelectItem: (nextItem) {
              widget.controller.updateItem(_collectUpdatedItem());
              Navigator.of(context).pushReplacement(
                MaterialPageRoute(
                  builder: (_) => EditBiltyScreen(
                    item: nextItem,
                    controller: widget.controller,
                    onVerified: widget.onVerified,
                  ),
                ),
              );
            },
          ),
          // Fallback notice banner if any
          if (_currentItem.isFallbackOcr)
            Container(
              width: double.infinity,
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
              color: const Color(0xFFFEF3C7),
              child: const Row(
                children: [
                  Icon(Icons.warning_amber_rounded, size: 16, color: Color(0xFFB45309)),
                  SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      'There is a technical issue with the server. Results may be inaccurate. Please review all fields.',
                      style: TextStyle(fontSize: 11, fontWeight: FontWeight.bold, color: Color(0xFF92400E)),
                    ),
                  ),
                ],
              ),
            ),

          // Quick Image / Document Strip Header
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
            color: Colors.white,
            child: Row(
              children: [
                ClipRRect(
                  borderRadius: BorderRadius.circular(6),
                  child: SizedBox(
                    width: 44,
                    height: 44,
                    child: Builder(
                      builder: (context) {
                        final isPdf = widget.item.fileName.toLowerCase().endsWith('.pdf') || widget.item.imagePath.toLowerCase().endsWith('.pdf');
                        final rawPages = widget.item.record['preview_pages'];
                        List<String> pagesList = [];
                        if (rawPages != null) {
                          try {
                            final dec = jsonDecode(rawPages);
                            if (dec is List) pagesList = dec.map((e) => e.toString()).toList();
                          } catch (_) {}
                        }
                        if (pagesList.isNotEmpty && File(pagesList.first).existsSync()) {
                          return Image.file(File(pagesList.first), fit: BoxFit.cover);
                        }
                        final bytes = BillingImageViewer.resolveBase64Bytes(widget.item);
                        if (bytes != null) {
                          return Image.memory(bytes, fit: BoxFit.cover, gaplessPlayback: true);
                        }
                        final pUrl = widget.item.record['preview_url'] ?? '';
                        if (pUrl.isNotEmpty) {
                          final server = widget.controller.geminiService.serverUrl.trim();
                          final fullUrl = pUrl.startsWith('http') ? pUrl : '$server${pUrl.startsWith('/') ? pUrl : '/$pUrl'}';
                          return Image.network(
                            fullUrl,
                            headers: AppConfigService.instance.buildAuthHeaders(widget.controller.activeSessionToken),
                            fit: BoxFit.cover,
                            errorBuilder: (_, _, _) => Container(
                              color: const Color(0xFFFEE2E2),
                              child: const Center(
                                child: Icon(Icons.picture_as_pdf, color: Color(0xFFDC2626), size: 22),
                              ),
                            ),
                          );
                        }
                        if (file.existsSync() && !isPdf) {
                          return Image.file(
                            file,
                            fit: BoxFit.cover,
                            errorBuilder: (_, _, _) => Container(
                              color: Colors.grey.shade200,
                              child: const Icon(Icons.image, size: 20, color: Colors.blueGrey),
                            ),
                          );
                        }
                        if (isPdf) {
                          return Container(
                            color: const Color(0xFFFEE2E2),
                            child: const Center(
                              child: Icon(Icons.picture_as_pdf, color: Color(0xFFDC2626), size: 22),
                            ),
                          );
                        }
                        return Container(
                          color: const Color(0xFFE0F2FE),
                          child: const Center(
                            child: Icon(Icons.description, size: 20, color: Color(0xFF0284C7)),
                          ),
                        );
                      },
                    ),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Builder(
                    builder: (context) {
                      final rawPages = widget.item.record['preview_pages'];
                      List<String> pagesList = [];
                      if (rawPages != null) {
                        try {
                          final dec = jsonDecode(rawPages);
                          if (dec is List) pagesList = dec.map((e) => e.toString()).toList();
                        } catch (_) {}
                      }
                      final pageCount = int.tryParse(widget.item.record['page_count'] ?? '') ?? (pagesList.isNotEmpty ? pagesList.length : 1);

                      return Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            children: [
                              Flexible(
                                child: Text(
                                  widget.item.fileName,
                                  style: const TextStyle(fontSize: 12, fontWeight: FontWeight.bold, color: brandNavy),
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                              if (pageCount > 1) ...[
                                const SizedBox(width: 6),
                                Container(
                                  padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 1.5),
                                  decoration: BoxDecoration(
                                    color: const Color(0xFF0284C7),
                                    borderRadius: BorderRadius.circular(4),
                                  ),
                                  child: Text(
                                    '$pageCount Pages',
                                    style: const TextStyle(color: Colors.white, fontSize: 9, fontWeight: FontWeight.bold),
                                  ),
                                ),
                              ],
                            ],
                          ),
                          const Text(
                            'Review and edit extracted fields below:',
                            style: TextStyle(fontSize: 11, color: Colors.grey),
                          ),
                        ],
                      );
                    },
                  ),
                ),
                OutlinedButton.icon(
                  onPressed: _openImageViewer,
                  icon: const Icon(Icons.image_outlined, size: 15),
                  label: const Text('View LR Image', style: TextStyle(fontSize: 11, fontWeight: FontWeight.bold)),
                  style: OutlinedButton.styleFrom(
                    foregroundColor: brandBlue,
                    side: const BorderSide(color: Color(0xFFBAE6FD)),
                    visualDensity: VisualDensity.compact,
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                  ),
                ),
              ],
            ),
          ),

          // 4 Tab Views
          Expanded(
            child: TabBarView(
              controller: _tabController,
              children: [
                _buildFormList(_basicKeys, Icons.description_outlined, 'Basic Logistics Details (LR & Vehicle)'),
                _buildFormList(_partyKeys, Icons.people_outline, 'Consignor & Consignee Details'),
                _buildFormList(_cargoKeys, Icons.inventory_2_outlined, 'Cargo, Packaging & Seal Details'),
                _buildFormList(_otherKeys, Icons.more_horiz_outlined, 'Invoice, E-Way Bill & Other Charges'),
              ],
            ),
          ),

          // Bottom Action Bar (Cancel / Back on left, Next on right)
          Container(
            padding: const EdgeInsets.all(16),
            decoration: BoxDecoration(
              color: Colors.white,
              boxShadow: [
                BoxShadow(
                  color: Colors.black.withAlpha(12),
                  blurRadius: 8,
                  offset: const Offset(0, -2),
                ),
              ],
            ),
            child: SafeArea(
              child: Row(
                children: [
                  Expanded(
                    flex: 1,
                    child: OutlinedButton(
                      onPressed: _handleCancelPressed,
                      style: OutlinedButton.styleFrom(
                        foregroundColor: const Color(0xFFDC2626),
                        side: const BorderSide(color: Color(0xFFFCA5A5)),
                        backgroundColor: const Color(0xFFFEF2F2),
                        padding: const EdgeInsets.symmetric(vertical: 14),
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                      ),
                      child: const Text(
                        'Cancel',
                        style: TextStyle(fontWeight: FontWeight.bold, fontSize: 13, color: Color(0xFFDC2626)),
                      ),
                    ),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    flex: 2,
                    child: ElevatedButton.icon(
                      onPressed: _handleNextAction,
                      icon: const Icon(Icons.arrow_forward, size: 18),
                      label: Text(
                        _tabController.index == 3 ? 'Next: Master Data' : 'Next',
                        style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 14),
                      ),
                      style: ElevatedButton.styleFrom(
                        backgroundColor: brandBlue,
                        foregroundColor: Colors.white,
                        padding: const EdgeInsets.symmetric(vertical: 14),
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),

          // Step Indicator Flow Bar
          StepIndicatorBar(
            currentStep: currentStep,
            controller: widget.controller,
          ),
        ],
      ),
    );
  }

  bool _isFieldInvalidOrEmpty(String key, String rawText) {
    final trimmed = rawText.trim();
    if (trimmed.isEmpty || trimmed == '-' || trimmed.toLowerCase() == 'null' || trimmed.toLowerCase() == 'none') {
      return true;
    }
    if (key == 'Loading Start date *') {
      return BatchItem.parseValidDate(trimmed) == null;
    }
    if (key == 'LoadingTime') {
      return BatchItem.parseStrictTime24h(trimmed) == null;
    }
    return false;
  }

  Widget _buildSingleField(String key) {
    final ctrl = _fieldControllers[key]!;
    final isMandatory = BatchItem.mandatoryKeys.contains(key);
    final isKeyDoc = key == 'grno (*)' || key == 'LR No *';
    final isDate = key == 'Valid Upto' ||
        key == 'invoiedt' ||
        key == 'grdt *' ||
        key == 'Loading Start date *' ||
        key == 'OrderDate' ||
        key == 'ExpectedDeliveryDate' ||
        key == 'Valid Up to *' ||
        key == 'ewaybilldt';
    final isTime = key == 'LoadingTime';
    final isMasterPicker = key == 'Customer Name *' || key == 'Vehicle Type *' || key == 'goods';
    final isSearch = key == 'orgrefcode' || key == 'destrefcode';

    return ValueListenableBuilder<TextEditingValue>(
      valueListenable: ctrl,
      builder: (context, value, _) {
        final isRed = isMandatory && _isFieldInvalidOrEmpty(key, value.text);
        final isEwbGreen = !isRed && _isFieldEwbHighlighted(key);

        final fieldDecoration = InputDecoration(
          labelText: _getFieldLabel(key),
          hintText: _getFieldPlaceholder(key),
          errorText: isTime && isRed
              ? (value.text.trim().isEmpty
                  ? 'Required (HH:MM)'
                  : 'Enter valid HH:MM (00-23:00-59)')
              : null,
          errorMaxLines: 2,
          hintStyle: const TextStyle(
            color: Color(0xFF94A3B8),
            fontSize: 13,
            fontStyle: FontStyle.italic,
            fontWeight: FontWeight.normal,
          ),
          labelStyle: TextStyle(
            fontSize: 13,
            color: isRed
                ? const Color(0xFFDC2626)
                : (isEwbGreen
                    ? const Color(0xFF047857)
                    : (isMandatory ? const Color(0xFF0284C7) : Colors.blueGrey)),
            fontWeight: (isRed || isMandatory || isEwbGreen) ? FontWeight.bold : FontWeight.normal,
          ),
          prefixIcon: isKeyDoc
              ? Icon(Icons.vpn_key_outlined, size: 18, color: isRed ? const Color(0xFFDC2626) : const Color(0xFF0284C7))
              : null,
          suffixIcon: isTime
              ? IconButton(
                  key: Key('time_picker_btn_$key'),
                  icon: const Icon(Icons.access_time, size: 16, color: Colors.blueGrey),
                  tooltip: 'Select time',
                  onPressed: () => pickTimeForController(
                    context,
                    ctrl,
                    anchorContext: _fieldGlobalKeys[key]?.currentContext ?? context,
                  ),
                )
              : (isDate
                  ? IconButton(
                      key: Key('date_picker_btn_$key'),
                      icon: const Icon(Icons.calendar_today, size: 16, color: Colors.blueGrey),
                      tooltip: 'Select date',
                      onPressed: () => pickDateForController(context, ctrl),
                    )
                  : (isMasterPicker
                      ? null
                      : (isSearch
                          ? const Icon(Icons.search, size: 18, color: Colors.blueGrey)
                          : null))),
          filled: true,
          fillColor: key == 'packing'
              ? const Color(0xFFF1F5F9)
              : (isRed ? const Color(0xFFFEF2F2) : const Color(0xFFF8FAFC)),
          contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
          border: OutlineInputBorder(
            borderRadius: BorderRadius.circular(10),
            borderSide: BorderSide(
              color: isRed
                  ? const Color(0xFFEF4444)
                  : (isEwbGreen ? const Color(0xFF10B981) : const Color(0xFFCBD5E1)),
              width: (isRed || isEwbGreen) ? 1.5 : 1.0,
            ),
          ),
          enabledBorder: OutlineInputBorder(
            borderRadius: BorderRadius.circular(10),
            borderSide: BorderSide(
              color: isRed
                  ? const Color(0xFFEF4444)
                  : (isEwbGreen ? const Color(0xFF10B981) : const Color(0xFFE2E8F0)),
              width: (isRed || isEwbGreen) ? 1.5 : 1.0,
            ),
          ),
          focusedBorder: OutlineInputBorder(
            borderRadius: BorderRadius.circular(10),
            borderSide: BorderSide(
              color: isRed
                  ? const Color(0xFFDC2626)
                  : (isEwbGreen ? const Color(0xFF059669) : const Color(0xFF0284C7)),
              width: 1.7,
            ),
          ),
        );
        const fieldStyle = TextStyle(
          fontSize: 14,
          fontWeight: FontWeight.w500,
          color: Color(0xFF0F172A),
          fontStyle: FontStyle.normal,
        );

        return Container(
          key: _fieldGlobalKeys[key],
          child: isMasterPicker
              ? InlineSearchableDropdownField(
                  fieldKey: Key('field_$key'),
                  toggleButtonKey: Key('picker_btn_$key'),
                  controller: ctrl,
                  focusNode: _fieldFocusNodes[key],
                  optionsProvider: () => _masterOptionsForKey(key),
                  decoration: fieldDecoration,
                  style: fieldStyle,
                  emptyOptionsMessage: _masterOptionsForKey(key).isEmpty
                      ? 'No master options loaded yet. Connect to server or type directly.'
                      : 'No matching entries found',
                  onOptionSelected: (_) {
                    if (key == 'Customer Name *') {
                      _autoFillGstFromParty('Customer Name *', 'cngrgstno *');
                    }
                  },
                )
              : TextField(
                  key: Key('field_$key'),
                  controller: ctrl,
                  focusNode: _fieldFocusNodes[key],
                  readOnly: key == 'packing',
                  keyboardType: key == 'Transit Days'
                      ? TextInputType.number
                      : TextInputType.text,
                  inputFormatters: (key == 'cngrgstno *' || key == 'cngegstno *')
                      ? [
                          FilteringTextInputFormatter.deny(RegExp(r'\s')),
                          LengthLimitingTextInputFormatter(15),
                        ]
                      : (key == 'Transit Days'
                          ? [FilteringTextInputFormatter.digitsOnly]
                          : null),
                  textCapitalization: (key == 'cngrgstno *' || key == 'cngegstno *')
                      ? TextCapitalization.characters
                      : TextCapitalization.none,
                  style: fieldStyle,
                  decoration: fieldDecoration,
                ),
        );
      },
    );
  }

  InputDecoration _ewbCellDecoration({
    required String hintText,
    required bool isGreen,
    String? labelText,
    Widget? suffixIcon,
  }) {
    final borderColor = isGreen ? const Color(0xFF10B981) : const Color(0xFFCBD5E1);
    final borderWidth = isGreen ? 1.5 : 1.0;
    return InputDecoration(
      isDense: true,
      labelText: labelText,
      labelStyle: TextStyle(
        fontSize: 11,
        fontWeight: isGreen ? FontWeight.w700 : FontWeight.w600,
        color: isGreen ? const Color(0xFF047857) : const Color(0xFF475569),
      ),
      hintText: hintText,
      hintStyle: const TextStyle(fontSize: 12, color: Color(0xFF94A3B8)),
      suffixIcon: suffixIcon,
      filled: true,
      fillColor: Colors.white,
      contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
      border: OutlineInputBorder(
        borderRadius: BorderRadius.circular(20),
        borderSide: BorderSide(color: borderColor, width: borderWidth),
      ),
      enabledBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(20),
        borderSide: BorderSide(color: borderColor, width: borderWidth),
      ),
      focusedBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(20),
        borderSide: BorderSide(
          color: isGreen ? const Color(0xFF059669) : const Color(0xFF0284C7),
          width: 1.6,
        ),
      ),
    );
  }

  Widget _buildEwbDetailsSection() {
    final total = _ewbItems.where(BatchItem.isEwbRowNonEmpty).length;
    final isOffline = _currentItem.ocrEngine == 'ml_fallback';

    return Container(
      key: const Key('ewb_details_section'),
      margin: const EdgeInsets.only(bottom: 14),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: const Color(0xFFE2E8F0)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
            child: Row(
              children: [
                Expanded(
                  child: Wrap(
                    crossAxisAlignment: WrapCrossAlignment.center,
                    spacing: 8,
                    runSpacing: 4,
                    children: [
                      const Text(
                        'E-Way Bill & Invoice Details',
                        style: TextStyle(
                          fontSize: 13,
                          fontWeight: FontWeight.w700,
                          color: Color(0xFF0F172A),
                        ),
                      ),
                      Container(
                        key: const Key('ewb_count_badge'),
                        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                        decoration: BoxDecoration(
                          color: const Color(0xFFF1F5F9),
                          borderRadius: BorderRadius.circular(999),
                          border: Border.all(color: const Color(0xFFE2E8F0)),
                        ),
                        child: Text(
                          '$total ${total == 1 ? 'E-Way Bill' : 'E-Way Bills'}',
                          style: const TextStyle(
                            fontSize: 10.5,
                            fontWeight: FontWeight.w600,
                            color: Color(0xFF334155),
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
            decoration: const BoxDecoration(
              color: Color(0xFFF8FAFC),
              border: Border.symmetric(
                horizontal: BorderSide(color: Color(0xFFE2E8F0)),
              ),
            ),
            child: const Row(
              children: [
                SizedBox(
                  width: 24,
                  child: Text(
                    'No.',
                    style: TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: Color(0xFF334155)),
                  ),
                ),
                SizedBox(width: 6),
                Expanded(
                  flex: 11,
                  child: Text(
                    'E-Way Bill No.',
                    style: TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: Color(0xFF334155)),
                  ),
                ),
                SizedBox(width: 6),
                Expanded(
                  flex: 10,
                  child: Text(
                    'Invoice No.',
                    style: TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: Color(0xFF334155)),
                  ),
                ),
                SizedBox(width: 6),
                SizedBox(
                  width: 40,
                  child: Text(
                    'Details',
                    textAlign: TextAlign.center,
                    style: TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: Color(0xFF334155)),
                  ),
                ),
              ],
            ),
          ),
          if (_ewbItems.isEmpty)
            const Padding(
              padding: EdgeInsets.symmetric(horizontal: 12, vertical: 16),
              child: Text(
                'No E-Way Bills extracted.',
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 12, color: Color(0xFF94A3B8)),
              ),
            )
          else
            for (var idx = 0; idx < _ewbItems.length; idx++)
              _buildSingleEwbRow(idx, isOffline),
        ],
      ),
    );
  }

  Widget _buildSingleEwbRow(int idx, bool isOffline) {
    final row = _ewbItems[idx];
    final ctrls = _ewbRowControllers[idx];
    final uf = row['updated_fields'] is List
        ? (row['updated_fields'] as List).map((e) => e.toString()).toSet()
        : <String>{};
    final isExpanded = row['expanded'] == true;
    final st = (row['status'] ?? 'pending').toString().trim();
    final msg = (row['message'] ?? BatchItem.ewbStatusMeta[st]?['message'] ?? 'Pending').toString();
    final visuals = _statusVisualsForEwb(st);
    final isInFlight = _ewbRowInFlight.contains(idx) || st == 'loading';
    final hasEwbText = ctrls.ewbNo.text.trim().isNotEmpty;
    final rowAttempts = BatchItem.getEwbRowRetryCount(row, overrideEwb: ctrls.ewbNo.text.trim());
    final isBlocked = !isOffline &&
        !isInFlight &&
        hasEwbText &&
        st != 'success' &&
        st != 'verified' &&
        rowAttempts >= BatchItem.maxEwbRetryAttempts;
    final canRetry = !isOffline && !isInFlight && !isBlocked && BatchItem.ewbRetryableRowStatuses.contains(st);
    final canFetch = !isOffline && !isInFlight && !isBlocked && !canRetry && st != 'success' && st != 'verified' && hasEwbText;

    Widget buildEwbDateField({
      required Key key,
      required TextEditingController controller,
      required String labelText,
      required String rowKey,
      required String greenKey,
      required Key pickerBtnKey,
    }) =>
        TextField(
          key: key,
          controller: controller,
          style: const TextStyle(fontSize: 12.5, color: Color(0xFF0F172A)),
          onChanged: (v) => _onEwbRowFieldChanged(idx, rowKey, v),
          decoration: _ewbCellDecoration(
            labelText: labelText,
            hintText: 'DD-MM-YYYY',
            isGreen: uf.contains(greenKey),
            suffixIcon: IconButton(
              key: pickerBtnKey,
              icon: const Icon(Icons.calendar_today, size: 15, color: Colors.blueGrey),
              tooltip: 'Select date',
              onPressed: () => pickDateForController(
                context,
                controller,
                onDatePicked: () => _onEwbRowFieldChanged(idx, rowKey, controller.text),
              ),
            ),
          ),
        );

    Widget buildInvDateField() => buildEwbDateField(
          key: Key('ewb_row_${idx}_invdt'),
          controller: ctrls.invoiedt,
          labelText: 'Invoice Date',
          rowKey: 'invoice_date',
          greenKey: 'invoice_date',
          pickerBtnKey: Key('ewb_row_${idx}_invdt_picker'),
        );

    Widget buildValidUptoField() => buildEwbDateField(
          key: Key('ewb_row_${idx}_validupto'),
          controller: ctrls.validUpto,
          labelText: 'E-Way Bill Valid Upto',
          rowKey: 'valid_upto',
          greenKey: 'valid_upto',
          pickerBtnKey: Key('ewb_row_${idx}_validupto_picker'),
        );

    Widget buildValGoodsField() => TextField(
          key: Key('ewb_row_${idx}_valgoods'),
          controller: ctrls.valgoods,
          keyboardType: const TextInputType.numberWithOptions(decimal: true),
          style: const TextStyle(fontSize: 12.5, color: Color(0xFF0F172A)),
          onChanged: (v) => _onEwbRowFieldChanged(idx, 'invoice_value', v),
          decoration: _ewbCellDecoration(
            labelText: 'Invoice Value (₹)',
            hintText: 'Enter value',
            isGreen: uf.contains('invoice_value'),
          ),
        );

    Widget buildStatusBlock() => Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(
              'API Status',
              style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: Color(0xFF475569)),
            ),
            const SizedBox(height: 5),
            Row(
              children: [
                Icon(visuals.icon, size: 15, color: visuals.fg),
                const SizedBox(width: 5),
                Expanded(
                  child: Text(
                    msg,
                    key: Key('ewb_row_${idx}_status'),
                    style: TextStyle(
                      fontSize: 12,
                      fontWeight: FontWeight.w600,
                      color: visuals.fg,
                    ),
                    softWrap: true,
                  ),
                ),
                if (!isOffline && (isInFlight || isBlocked || canFetch || canRetry))
                  Material(
                    color: Colors.transparent,
                    child: InkWell(
                      key: Key('ewb_row_${idx}_fetch_btn'),
                      onTap: (isInFlight || isBlocked) ? null : () => _fetchSingleEwbRow(idx),
                      borderRadius: BorderRadius.circular(9),
                      child: Container(
                        padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
                        decoration: BoxDecoration(
                          borderRadius: BorderRadius.circular(9),
                          gradient: LinearGradient(
                            begin: Alignment.topLeft,
                            end: Alignment.bottomRight,
                            colors: isBlocked
                                ? const [Color(0xFFF1F5F9), Color(0xFFE2E8F0)]
                                : (isInFlight
                                    ? const [Color(0xFFF0F9FF), Color(0xFFE0F2FE)]
                                    : (canRetry
                                        ? const [Color(0xFFFFFBEB), Color(0xFFFDE68A)]
                                        : const [Color(0xFFF0F9FF), Color(0xFFBAE6FD)])),
                          ),
                          border: Border.all(
                            color: isBlocked
                                ? const Color(0xFFCBD5E1)
                                : (isInFlight
                                    ? const Color(0xFFE0F2FE)
                                    : (canRetry ? const Color(0xE6FCD34D) : const Color(0xE67DD3FC))),
                            width: 1,
                          ),
                          boxShadow: isBlocked
                              ? const [
                                  BoxShadow(
                                    color: Color(0x140F172A),
                                    offset: Offset(0, 1),
                                    blurRadius: 3,
                                  ),
                                  BoxShadow(
                                    color: Color(0xD9FFFFFF),
                                    offset: Offset(-1, -1),
                                    blurRadius: 2,
                                  ),
                                ]
                              : [
                                  BoxShadow(
                                    color: isInFlight
                                        ? const Color(0x260284C7)
                                        : (canRetry ? const Color(0x3CD97706) : const Color(0x3C0284C7)),
                                    offset: Offset(0, isInFlight ? 2 : 3),
                                    blurRadius: isInFlight ? 4 : 6,
                                    spreadRadius: -1,
                                  ),
                                  const BoxShadow(
                                    color: Color(0xE6FFFFFF),
                                    offset: Offset(-1, -1),
                                    blurRadius: 3,
                                  ),
                                ],
                        ),
                        child: isBlocked
                            ? const Row(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Icon(Icons.block, size: 11, color: Color(0xFF64748B)),
                                  SizedBox(width: 4),
                                  Text(
                                    'Blocked',
                                    style: TextStyle(
                                      fontSize: 11,
                                      fontWeight: FontWeight.w700,
                                      color: Color(0xFF64748B),
                                    ),
                                  ),
                                ],
                              )
                            : (isInFlight
                                ? const Row(
                                    mainAxisSize: MainAxisSize.min,
                                    children: [
                                      SizedBox(
                                        width: 11,
                                        height: 11,
                                        child: CircularProgressIndicator(
                                          strokeWidth: 1.8,
                                          valueColor: AlwaysStoppedAnimation<Color>(Color(0xFF0369A1)),
                                        ),
                                      ),
                                      SizedBox(width: 5),
                                      Text(
                                        'Loading...',
                                        style: TextStyle(
                                          fontSize: 11,
                                          fontWeight: FontWeight.w700,
                                          color: Color(0xFF0369A1),
                                        ),
                                      ),
                                    ],
                                  )
                                : Text(
                                    canRetry ? 'Retry' : 'Fetch',
                                    style: TextStyle(
                                      fontSize: 11,
                                      fontWeight: FontWeight.w700,
                                      color: canRetry ? const Color(0xFF92400E) : const Color(0xFF0369A1),
                                    ),
                                  )),
                      ),
                    ),
                  ),
              ],
            ),
          ],
        );

    return Container(
      key: Key('ewb_row_$idx'),
      decoration: BoxDecoration(
        border: idx > 0 ? const Border(top: BorderSide(color: Color(0xFFF1F5F9))) : null,
      ),
      padding: const EdgeInsets.fromLTRB(10, 8, 10, 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              SizedBox(
                width: 24,
                child: Text(
                  '${idx + 1}',
                  style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w500, color: Color(0xFF64748B)),
                ),
              ),
              const SizedBox(width: 6),
              Expanded(
                flex: 11,
                child: TextField(
                  key: Key('ewb_row_${idx}_ewb'),
                  controller: ctrls.ewbNo,
                  keyboardType: TextInputType.number,
                  style: const TextStyle(fontSize: 12.5, color: Color(0xFF0F172A)),
                  onChanged: (v) => _onEwbRowFieldChanged(idx, 'ewaybill_no', v),
                  decoration: _ewbCellDecoration(
                    hintText: '12-digit EWB No.',
                    isGreen: uf.contains('ewaybill_no'),
                  ),
                ),
              ),
              const SizedBox(width: 6),
              Expanded(
                flex: 10,
                child: TextField(
                  key: Key('ewb_row_${idx}_invno'),
                  controller: ctrls.invoiceno,
                  style: const TextStyle(fontSize: 12.5, color: Color(0xFF0F172A)),
                  onChanged: (v) => _onEwbRowFieldChanged(idx, 'invoice_no', v),
                  decoration: _ewbCellDecoration(
                    hintText: 'Invoice No.',
                    isGreen: uf.contains('invoice_no'),
                  ),
                ),
              ),
              const SizedBox(width: 6),
              SizedBox(
                width: 40,
                child: IconButton(
                  key: Key('ewb_row_${idx}_chevron'),
                  padding: EdgeInsets.zero,
                  constraints: const BoxConstraints.tightFor(width: 34, height: 34),
                  icon: Icon(
                    isExpanded ? Icons.keyboard_arrow_up : Icons.keyboard_arrow_down,
                    color: const Color(0xFF1E293B),
                  ),
                  onPressed: () {
                    setState(() {
                      row['expanded'] = !isExpanded;
                    });
                  },
                ),
              ),
            ],
          ),
          if (isExpanded)
            Container(
              key: Key('ewb_row_${idx}_details'),
              margin: const EdgeInsets.only(top: 8),
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(
                color: const Color(0xFFF8FAFC),
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: const Color(0xFFE2E8F0)),
              ),
              child: LayoutBuilder(
                builder: (context, constraints) {
                  if (constraints.maxWidth >= 320) {
                    return Column(
                      children: [
                        Row(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Expanded(child: buildInvDateField()),
                            const SizedBox(width: 10),
                            Expanded(child: buildValidUptoField()),
                          ],
                        ),
                        const SizedBox(height: 10),
                        Row(
                          crossAxisAlignment: CrossAxisAlignment.center,
                          children: [
                            Expanded(child: buildValGoodsField()),
                            const SizedBox(width: 10),
                            Expanded(child: buildStatusBlock()),
                          ],
                        ),
                      ],
                    );
                  }
                  return Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      buildInvDateField(),
                      const SizedBox(height: 10),
                      buildValidUptoField(),
                      const SizedBox(height: 10),
                      buildValGoodsField(),
                      const SizedBox(height: 10),
                      buildStatusBlock(),
                    ],
                  );
                },
              ),
            ),
        ],
      ),
    );
  }

  List<Widget> _buildFormFieldRows(List<String> keys) {
    final rows = <Widget>[];
    final skipKeys = <String>{};
    for (final key in keys) {
      if (skipKeys.contains(key)) continue;
      if (key == 'ewaybillno') {
        rows.add(_buildEwbDetailsSection());
      } else if (key == 'Valid Upto' || key == 'invoiceno' || key == 'invoiedt' || key == 'valgoods') {
        continue;
      } else if (key == 'ewaybilldt') {
        rows.add(
          Padding(
            padding: const EdgeInsets.only(bottom: 14),
            child: LayoutBuilder(
              builder: (context, constraints) {
                if (constraints.maxWidth >= 420) {
                  return Row(
                    key: const Key('row_ewaybill_date_status'),
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Expanded(child: _buildSingleField('ewaybilldt')),
                      const SizedBox(width: 10),
                      Expanded(child: _buildEwaybillStatusWidget()),
                    ],
                  );
                }
                return Column(
                  key: const Key('col_ewaybill_date_status'),
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    _buildSingleField('ewaybilldt'),
                    const SizedBox(height: 8),
                    _buildEwaybillStatusWidget(),
                  ],
                );
              },
            ),
          ),
        );
      } else if (key == 'Loading Start date *' && keys.contains('LoadingTime')) {
        skipKeys.add('LoadingTime');
        rows.add(
          Padding(
            padding: const EdgeInsets.only(bottom: 14),
            child: Row(
              key: const Key('row_loading_date_time'),
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Expanded(child: _buildSingleField('Loading Start date *')),
                const SizedBox(width: 10),
                Expanded(child: _buildSingleField('LoadingTime')),
              ],
            ),
          ),
        );
      } else if (key == 'OrderNo' && keys.contains('OrderDate')) {
        skipKeys.add('OrderDate');
        rows.add(
          Padding(
            padding: const EdgeInsets.only(bottom: 14),
            child: Row(
              key: const Key('row_order_no_date'),
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Expanded(child: _buildSingleField('OrderNo')),
                const SizedBox(width: 10),
                Expanded(child: _buildSingleField('OrderDate')),
              ],
            ),
          ),
        );
      } else {
        rows.add(
          Padding(
            padding: const EdgeInsets.only(bottom: 14),
            child: _buildSingleField(key),
          ),
        );
      }
    }
    return rows;
  }

  Widget _buildFormList(List<String> keys, IconData sectionIcon, String sectionTitle) {
    return ListView(
      keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
      padding: EdgeInsets.fromLTRB(16, 16, 16, 16 + MediaQuery.viewInsetsOf(context).bottom),
      children: [
        Row(
          children: [
            Icon(sectionIcon, size: 16, color: const Color(0xFF0284C7)),
            const SizedBox(width: 8),
            Expanded(
              child: Text(
                sectionTitle,
                style: const TextStyle(fontSize: 13, fontWeight: FontWeight.bold, color: Colors.blueGrey),
                overflow: TextOverflow.ellipsis,
              ),
            ),
          ],
        ),
        if (_hasAnyEwbGreenHighlight) ...[
          const SizedBox(height: 6),
          const Row(
            key: Key('ewaybill_highlight_hint'),
            children: [
              Icon(Icons.circle, size: 8, color: Color(0xFF10B981)),
              SizedBox(width: 6),
              Expanded(
                child: Text(
                  'Green border indicates information updated from E-Way Bill.',
                  style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: Color(0xFF047857)),
                ),
              ),
            ],
          ),
        ],
        const SizedBox(height: 12),
        Card(
          elevation: 0,
          color: Colors.white,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(16),
            side: const BorderSide(color: Color(0xFFE2E8F0)),
          ),
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              children: _buildFormFieldRows(keys),
            ),
          ),
        ),
        const SizedBox(height: 12),
      ],
    );
  }

  String _getFieldPlaceholder(String key) {
    switch (key) {
      case 'grno (*)':
      case 'LR No *':
        return 'Enter LR / Consignment No. (e.g. BNF-2024-001)';
      case 'grdt *':
        return 'DD-MM-YYYY';
      case 'ewaybilldt':
        return 'DD-MM-YYYY (Default: LR Date)';
      case 'Customer Name *':
        return 'Enter Customer Name (e.g. Patanjali)';
      case 'orgrefcode':
        return 'Origin Station / Branch code';
      case 'destrefcode':
        return 'Destination Station / Branch code';
      case 'PickupPoint':
        return 'Same as Origin Station';
      case 'DeliveryPoint':
        return 'Same as Destination Station';
      case 'Vehicle No *':
        return 'Enter Vehicle No. (e.g. MH12AB1234)';
      case 'Vehicle Type *':
        return 'Search Vehicle Type (e.g. 32 FT Open, TAURUS)...';
      case 'cngr *':
        return 'Enter Consignor (Sender) Name';
      case 'cnge *':
        return 'Enter Consignee (Receiver) Name';
      case 'cngrgstno *':
        return '15-digit Consignor GSTIN';
      case 'cngegstno *':
        return '15-digit Consignee GSTIN';
      case 'Depatment Name':
        return 'Enter Department';
      case 'goods':
        return 'Search Description of Goods (e.g. AUTO PARTS)...';
      case 'bookedpckgs':
        return 'Number of packages (e.g. 10)';
      case 'packing':
        return 'Box';
      case 'bookedaweight':
        return 'Actual weight in KG (e.g. 150.00)';
      case 'bookedcweight':
        return 'Charged weight in KG (e.g. 150.00)';
      case 'pmark':
        return 'Leave blank';
      case 'valgoods':
        return 'Declared goods value (₹)';
      case 'productcode':
        return 'Product code';
      case 'ewaybillno':
        return '12-digit E-Way Bill No.';
      case 'Valid Upto':
        return 'DD-MM-YYYY';
      case 'invoiceno':
        return 'Invoice number';
      case 'invoiedt':
        return 'DD-MM-YYYY';
      case 'grtype':
        return 'Paid, To Pay, or TBB';
      case 'oamount':
        return '0.00';
      case 'Driver Name *':
        return 'Driver Full Name';
      case 'Mobile no   *':
        return '10-digit mobile number';
      case 'Liscense No *':
        return 'e.g. KA23 20000044025';
      case 'Valid Up to *':
        return 'DD-MM-YYYY';
      case 'Loading Start date *':
        return 'DD-MM-YYYY';
      case 'LoadingTime':
        return 'HH:MM';
      case 'ShipmentNo':
        return 'Enter Shipment No';
      case 'Reference':
        return 'Enter Reference';
      case 'OrderNo':
        return 'Enter Order No';
      case 'OrderDate':
        return 'DD-MM-YYYY';
      case 'ExpectedDeliveryDate':
        return 'DD-MM-YYYY';
      case 'Transit Days':
        return 'Auto / Days';
      case 'freight  *':
        return '0.00';
      default:
        return 'Enter $key';
    }
  }

  String _getFieldLabel(String key) {
    switch (key) {
      case 'grno (*)':
      case 'LR No *': return 'LR / Consignment No. *';
      case 'grdt *': return 'LR Date *';
      case 'ewaybilldt': return 'E-Way Bill Date';
      case 'Customer Name *': return 'Customer Name *';
      case 'orgrefcode': return 'Origin Station';
      case 'destrefcode': return 'Destination Station';
      case 'PickupPoint': return 'Pickup Point';
      case 'DeliveryPoint': return 'Delivery Point';
      case 'Vehicle No *': return 'Vehicle No. *';
      case 'Vehicle Type *': return 'Vehicle Type *';
      case 'ShipmentNo': return 'Shipment No *';
      case 'cngr *': return 'Consignor Name *';
      case 'cnge *': return 'Consignee Name *';
      case 'cngrgstno *': return 'Consignor GSTIN *';
      case 'cngegstno *': return 'Consignee GSTIN';
      case 'Reference': return 'Reference';
      case 'Depatment Name': return 'Department Name';
      case 'goods': return 'Description of Goods *';
      case 'bookedpckgs': return 'Packages';
      case 'packing': return 'Packing';
      case 'bookedaweight': return 'Actual Weight (KG)';
      case 'bookedcweight': return 'Charged Weight (KG)';
      case 'pmark': return 'Seal No / Private Mark';
      case 'valgoods': return 'Declared Value (₹)';
      case 'productcode': return 'Product Code';
      case 'ewaybillno': return 'E-Way Bill No.';
      case 'Valid Upto': return 'E-Way Bill Valid Upto';
      case 'invoiceno': return 'Invoice No.';
      case 'invoiedt': return 'Invoice Date';
      case 'grtype': return 'GR Type';
      case 'oamount': return 'Other Charges (₹)';
      case 'ExpectedDeliveryDate': return 'Expected Delivery Date';
      case 'Transit Days': return 'Transit Days';
      case 'Driver Name *': return 'Driver Name *';
      case 'Mobile no   *': return 'Mobile No *';
      case 'Liscense No *': return 'License No *';
      case 'Valid Up to *': return 'Valid Up to *';
      case 'Loading Start date *': return 'Loading Date *';
      case 'LoadingTime': return 'Loading Time *';
      case 'OrderNo': return 'Order No';
      case 'OrderDate': return 'Order Date';
      case 'freight  *': return 'Freight Charge *';
      default: return key;
    }
  }
}

/// Per-row controllers for the expandable E-Way Bill & Invoice table on Android.
class _EwbRowControllers {
  final TextEditingController ewbNo;
  final TextEditingController invoiceno;
  final TextEditingController invoiedt;
  final TextEditingController validUpto;
  final TextEditingController valgoods;

  _EwbRowControllers({
    required this.ewbNo,
    required this.invoiceno,
    required this.invoiedt,
    required this.validUpto,
    required this.valgoods,
  });

  factory _EwbRowControllers.fromMap(Map<String, dynamic> row) {
    return _EwbRowControllers(
      ewbNo: TextEditingController(text: (row['ewaybill_no'] ?? '').toString()),
      invoiceno: TextEditingController(text: (row['invoice_no'] ?? '').toString()),
      invoiedt: TextEditingController(text: (row['invoice_date'] ?? '').toString()),
      validUpto: TextEditingController(text: (row['valid_upto'] ?? '').toString()),
      valgoods: TextEditingController(text: (row['invoice_value'] ?? '').toString()),
    );
  }

  void syncFromMap(Map<String, dynamic> row) {
    ewbNo.text = (row['ewaybill_no'] ?? '').toString();
    invoiceno.text = (row['invoice_no'] ?? '').toString();
    invoiedt.text = (row['invoice_date'] ?? '').toString();
    validUpto.text = (row['valid_upto'] ?? '').toString();
    valgoods.text = (row['invoice_value'] ?? '').toString();
  }

  void dispose() {
    ewbNo.dispose();
    invoiceno.dispose();
    invoiedt.dispose();
    validUpto.dispose();
    valgoods.dispose();
  }
}

/// Standardized Confirmation Dialog for Step 2 Cancel Verification
Future<bool> showCancelVerificationConfirmation(BuildContext context) async {
  final result = await showDialog<bool>(
    context: context,
    barrierDismissible: false,
    builder: (BuildContext dialogContext) {
      return AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        titlePadding: const EdgeInsets.fromLTRB(20, 20, 20, 8),
        contentPadding: const EdgeInsets.fromLTRB(20, 8, 20, 16),
        actionsPadding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
        title: const Text(
          'Cancel Verification?',
          style: TextStyle(fontWeight: FontWeight.bold, fontSize: 18, color: Color(0xFF0F172A)),
        ),
        content: const Text(
          'Are you sure you want to cancel verification? Any unsaved changes may be lost.',
          style: TextStyle(fontSize: 14, color: Color(0xFF475569), height: 1.4),
        ),
        actions: [
          Wrap(
            alignment: WrapAlignment.end,
            spacing: 8,
            runSpacing: 8,
            children: [
              OutlinedButton(
                onPressed: () => Navigator.of(dialogContext).pop(false),
                style: OutlinedButton.styleFrom(
                  foregroundColor: const Color(0xFF475569),
                  side: const BorderSide(color: Color(0xFFCBD5E1)),
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                ),
                child: const Text(
                  'Continue Verification',
                  style: TextStyle(fontWeight: FontWeight.w600, fontSize: 13),
                ),
              ),
              ElevatedButton(
                onPressed: () => Navigator.of(dialogContext).pop(true),
                style: ElevatedButton.styleFrom(
                  backgroundColor: const Color(0xFFDC2626),
                  foregroundColor: Colors.white,
                  elevation: 0,
                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                ),
                child: const Text(
                  'Yes, Cancel',
                  style: TextStyle(fontWeight: FontWeight.bold, fontSize: 13),
                ),
              ),
            ],
          ),
        ],
      );
    },
  );
  return result ?? false;
}
