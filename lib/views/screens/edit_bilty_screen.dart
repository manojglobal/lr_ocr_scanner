import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../../models/batch_item.dart';
import '../../services/master_data_service.dart';
import '../../state/batch_controller.dart';
import '../widgets/billing_image_viewer.dart';
import '../widgets/date_picker_field_helper.dart';
import '../widgets/inline_searchable_dropdown_field.dart';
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
  final Map<String, String> _lastControllerTexts = {};
  bool _isRefreshingEwaybill = false;
  int _ewbLookupRequestSeq = 0;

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
    'valgoods',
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
    'grtype',
    'oamount',
    'ExpectedDeliveryDate',
    'Transit Days',
  ];

  void _syncEwbStateFromItem(BatchItem item) {
    _ewbEnrichment = BatchItem.normalizeEwbEnrichment(
      item.ewaybillEnrichment,
      record: item.record,
      ocrEngine: item.ocrEngine,
    );
    _ewbManualFields = List<String>.from(item.ewaybillManualFields);
  }

  List<String> get _activeEwbUpdatedFields {
    final raw = _ewbEnrichment['updated_fields'];
    if (raw is List) {
      return raw.map((e) => e.toString()).toList();
    }
    return const [];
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

    if (key == 'ewaybillno') {
      final trimmed = cur.trim();
      final prevEwb = (_ewbEnrichment['ewaybill_no'] ?? '').toString().trim();
      if (trimmed == prevEwb) return;
      final nextStatus = trimmed.isEmpty ? 'missing_number' : 'refresh_required';
      _ewbEnrichment = {
        'status': nextStatus,
        'message': BatchItem.ewbStatusMeta[nextStatus]!['message']!,
        'ewaybill_no': trimmed,
        'updated_fields': <String>[],
        'api_field_values': <String, String>{},
        'checked_at': null,
      };
      _ewbManualFields = <String>[];
      return;
    }

    if (!_isFieldEwbHighlighted(key)) return;
    final apiVals = _ewbEnrichment['api_field_values'];
    final baselineRaw = (apiVals is Map && apiVals.containsKey(key))
        ? apiVals[key]?.toString()
        : _currentItem.record[key];
    final normNew = BatchItem.normalizeEwbCompareValue(cur);
    final normBase = BatchItem.normalizeEwbCompareValue(baselineRaw);
    if (normNew != normBase) {
      final nextUpdated = _activeEwbUpdatedFields.where((k) => k != key).toList();
      _ewbEnrichment = Map<String, dynamic>.from(_ewbEnrichment)
        ..['updated_fields'] = nextUpdated;
      if (!_ewbManualFields.contains(key)) {
        _ewbManualFields.add(key);
      }
    }
  }

  Future<void> _refreshEwaybillDetails() async {
    if (_isRefreshingEwaybill) return;
    final currentEngine = _currentItem.ocrEngine;
    if (currentEngine == 'ml_fallback') {
      if (mounted) {
        setState(() {
          _ewbEnrichment = BatchItem.normalizeEwbEnrichment(
            const {'status': 'offline'},
            record: _currentItem.record,
            ocrEngine: currentEngine,
          );
        });
      }
      return;
    }

    final snapshotItem = _collectUpdatedItem();
    final rawEwb = (_fieldControllers['ewaybillno']?.text ?? '').trim();
    if (rawEwb.isEmpty) {
      if (mounted) {
        setState(() {
          _ewbEnrichment = BatchItem.normalizeEwbEnrichment(
            const {'status': 'missing_number', 'updated_fields': <String>[]},
            record: snapshotItem.record,
          );
          _ewbManualFields = <String>[];
          _collectUpdatedItem();
        });
      }
      return;
    }
    if (!RegExp(r'^\d{12}$').hasMatch(rawEwb)) {
      if (mounted) {
        setState(() {
          _ewbEnrichment = BatchItem.normalizeEwbEnrichment(
            {'status': 'invalid_number', 'ewaybill_no': rawEwb, 'updated_fields': <String>[]},
            record: snapshotItem.record,
          );
          _ewbManualFields = <String>[];
          _collectUpdatedItem();
        });
      }
      return;
    }

    final reqSeq = ++_ewbLookupRequestSeq;
    final itemId = _currentItem.id;
    setState(() {
      _isRefreshingEwaybill = true;
      _ewbEnrichment = {
        'status': 'loading',
        'message': BatchItem.ewbStatusMeta['loading']!['message']!,
        'ewaybill_no': rawEwb,
        'updated_fields': _activeEwbUpdatedFields,
        'api_field_values': _ewbEnrichment['api_field_values'] ?? <String, String>{},
      };
    });

    try {
      final resp = await widget.controller.geminiService.lookupEwaybillDetails(
        ewaybillNo: rawEwb,
        currentData: Map<String, String>.from(snapshotItem.record),
        manualFields: List<String>.from(_ewbManualFields),
        sessionToken: widget.controller.activeSessionToken,
      );
      if (!mounted || reqSeq != _ewbLookupRequestSeq || _currentItem.id != itemId) return;
      final liveEwb = (_fieldControllers['ewaybillno']?.text ?? '').trim();
      if (liveEwb != rawEwb) return;

      final nextMeta = BatchItem.normalizeEwbEnrichment(
        resp['ewaybill_enrichment'],
        record: snapshotItem.record,
      );
      final rawData = resp['data'];
      final mergedRecord = Map<String, String>.from(snapshotItem.record);
      if (rawData is Map) {
        rawData.forEach((k, v) {
          if (k != null && v != null) {
            mergedRecord[k.toString()] = v.toString();
          }
        });
      }

      _suppressAutoCalcListeners = true;
      try {
        setState(() {
          _ewbEnrichment = nextMeta;
          if (resp['success'] == true) {
            _ewbManualFields = <String>[];
          }
          _currentItem = _currentItem.copyWith(
            record: mergedRecord,
            ewaybillEnrichment: nextMeta,
            ewaybillManualFields: List<String>.from(_ewbManualFields),
          );
          for (final entry in _fieldControllers.entries) {
            final newVal = _currentItem.resolveField(entry.key);
            if (entry.value.text != newVal) {
              entry.value.text = newVal;
            }
            _lastControllerTexts[entry.key] = entry.value.text;
          }
          _prevMirrorGrdt = (_fieldControllers['grdt *']?.text ?? '').trim();
          _prevPartyNames['cngr *'] = (_fieldControllers['cngr *']?.text ?? '').trim();
          _prevPartyNames['cnge *'] = (_fieldControllers['cnge *']?.text ?? '').trim();
        });
      } finally {
        _suppressAutoCalcListeners = false;
      }
      widget.controller.updateItem(_collectUpdatedItem());
    } finally {
      if (mounted) {
        setState(() {
          _isRefreshingEwaybill = false;
        });
      } else {
        _isRefreshingEwaybill = false;
      }
    }
  }

  ({Color bg, Color border, Color fg, IconData icon, bool showRefresh}) _statusVisualsForEwb(String status) {
    final tone = BatchItem.ewbStatusMeta[status]?['tone'] ?? 'grey';
    final canRefresh = const {
      'not_found',
      'invalid_number',
      'server_error',
      'network_error',
      'timeout',
      'auth_error',
      'access_denied',
      'rate_limited',
      'organization_required',
      'gstin_required',
      'refresh_required',
    }.contains(status);

    switch (tone) {
      case 'blue':
        return (
          bg: const Color(0xFFF0F9FF),
          border: const Color(0xFFBAE6FD),
          fg: const Color(0xFF0369A1),
          icon: Icons.sync,
          showRefresh: false,
        );
      case 'green':
        return (
          bg: const Color(0xFFECFDF5),
          border: const Color(0xFFA7F3D0),
          fg: const Color(0xFF047857),
          icon: Icons.check_circle_outline,
          showRefresh: false,
        );
      case 'red':
        return (
          bg: const Color(0xFFFEF2F2),
          border: const Color(0xFFFECACA),
          fg: const Color(0xFFB91C1C),
          icon: Icons.error_outline,
          showRefresh: canRefresh,
        );
      case 'amber':
        return (
          bg: const Color(0xFFFFFBEB),
          border: const Color(0xFFFDE68A),
          fg: const Color(0xFF92400E),
          icon: Icons.warning_amber_rounded,
          showRefresh: canRefresh,
        );
      default:
        return (
          bg: const Color(0xFFF8FAFC),
          border: const Color(0xFFE2E8F0),
          fg: const Color(0xFF475569),
          icon: Icons.info_outline,
          showRefresh: canRefresh,
        );
    }
  }

  Widget _buildEwaybillStatusWidget() {
    final status = (_ewbEnrichment['status'] ?? 'missing_number').toString();
    final msg = (_ewbEnrichment['message'] ?? BatchItem.ewbStatusMeta[status]?['message'] ?? '').toString();
    final visuals = _statusVisualsForEwb(status);
    final isOffline = _currentItem.ocrEngine == 'ml_fallback' || status == 'offline' || status == 'disabled';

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
              if (visuals.showRefresh && !isOffline) ...[
                const SizedBox(width: 4),
                TextButton(
                  key: const Key('btn_refresh_ewaybill'),
                  onPressed: _isRefreshingEwaybill ? null : _refreshEwaybillDetails,
                  style: TextButton.styleFrom(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                    minimumSize: const Size(0, 26),
                    tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                  ),
                  child: Text(
                    _isRefreshingEwaybill ? '...' : 'Refresh',
                    style: const TextStyle(fontSize: 11, fontWeight: FontWeight.bold),
                  ),
                ),
              ],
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
        val = BatchItem.sanitizeEwbValidUpto(val);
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
        gstCtrl.text = '';
        _prevAutoFilledGst[gstKey] = '';
      }
      return;
    }

    final matched = MasterDataService.instance.matchPartyGst(newName);
    if (matched != null && matched.isNotEmpty) {
      if (gstCtrl.text != matched) {
        gstCtrl.text = matched;
      }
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
    final validEwb = BatchItem.sanitizeEwbValidUpto(validUptoCtrl?.text ?? '');

    if (fromBaseOrEwb && !_loadingDateManual && loadingCtrl != null) {
      _setControllerTextSilently('Loading Start date *', validGrdt);
    }

    if (fromBaseOrEwb && !_transitDaysManual && transitCtrl != null) {
      final d1 = BatchItem.parseValidDate(validGrdt);
      final d2 = BatchItem.parseValidDate(validEwb);
      if (d1 != null && d2 != null) {
        final diff = d2.difference(d1).inDays;
        if (diff >= 0) {
          _setControllerTextSilently('Transit Days', diff.toString());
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
      } else if (entry.key == 'PickupPoint') {
        updated['PickupPoint'] = textVal;
        updated['pickup_point'] = textVal;
        updated['pickuppoint'] = textVal;
      } else if (entry.key == 'DeliveryPoint') {
        updated['DeliveryPoint'] = textVal;
        updated['delivery_point'] = textVal;
        updated['deliverypoint'] = textVal;
      } else if (entry.key == 'ewaybilldt') {
        updated['ewaybilldt'] = textVal;
        updated['EwayBillDate'] = textVal;
        updated['ewaybilldate'] = textVal;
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
      } else if (entry.key == 'Vehicle No *') {
        updated['vehno'] = textVal;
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
        final cleanEwbValid = BatchItem.sanitizeEwbValidUpto(textVal);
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
      ewaybillEnrichment: Map<String, dynamic>.from(_ewbEnrichment),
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
      final cleanEwb = BatchItem.sanitizeEwbValidUpto(ewbCtrl.text);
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
          Navigator.of(context).pop();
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
          onPressed: () async {
            final shouldCancel = await showCancelVerificationConfirmation(context);
            if (shouldCancel && context.mounted) {
              final rec = Map<String, String>.from(widget.item.record);
              rec['is_cancelled'] = 'true';
              rec['pending_verification'] = 'true';
              widget.controller.updateItem(widget.item.copyWith(record: rec));
              Navigator.of(context).pop();
            }
          },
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
                      onPressed: () async {
                        final shouldCancel = await showCancelVerificationConfirmation(context);
                        if (shouldCancel && context.mounted) {
                          final rec = Map<String, String>.from(widget.item.record);
                          rec['is_cancelled'] = 'true';
                          rec['pending_verification'] = 'true';
                          widget.controller.updateItem(widget.item.copyWith(record: rec));
                          Navigator.of(context).pop();
                        }
                      },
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
          fillColor: isRed ? const Color(0xFFFEF2F2) : const Color(0xFFF8FAFC),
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

  List<Widget> _buildFormFieldRows(List<String> keys) {
    final rows = <Widget>[];
    final skipKeys = <String>{};
    for (final key in keys) {
      if (skipKeys.contains(key)) continue;
      if (key == 'ewaybilldt') {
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
      } else if (key == 'ewaybillno') {
        final curEwbNo = (_fieldControllers['ewaybillno']?.text ?? '').trim();
        final isOffline = _currentItem.ocrEngine == 'ml_fallback';
        rows.add(
          Padding(
            padding: const EdgeInsets.only(bottom: 14),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Expanded(child: _buildSingleField('ewaybillno')),
                if (curEwbNo.isNotEmpty && !isOffline) ...[
                  const SizedBox(width: 8),
                  Padding(
                    padding: const EdgeInsets.only(top: 4),
                    child: OutlinedButton(
                      key: const Key('btn_fetch_ewaybill_other'),
                      onPressed: _isRefreshingEwaybill ? null : _refreshEwaybillDetails,
                      style: OutlinedButton.styleFrom(
                        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 12),
                        side: const BorderSide(color: Color(0xFF0284C7)),
                      ),
                      child: Text(
                        _isRefreshingEwaybill ? '...' : 'Fetch',
                        style: const TextStyle(fontSize: 12, fontWeight: FontWeight.bold),
                      ),
                    ),
                  ),
                ],
              ],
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
        if (_activeEwbUpdatedFields.isNotEmpty) ...[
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
        return 'Packing type (e.g. Cartons, Bags)';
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
