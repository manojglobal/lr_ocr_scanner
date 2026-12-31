import 'dart:convert';
import '../../services/excel_service.dart';
import 'package:flutter/material.dart';
import 'package:shared_preferences/shared_preferences.dart';
import '../../config/document_schema.dart';
import '../../models/batch_item.dart';
import '../../services/master_data_service.dart';
import '../../state/batch_controller.dart';
import '../widgets/step_indicator_bar.dart';
import 'excel_generated_screen.dart';

/// Screen 8: Excel Preview (BNF GR Import Format - 52 Columns).
class ExcelPreviewScreen extends StatefulWidget {
  final BatchProcessingController controller;
  final int initialTab;

  const ExcelPreviewScreen({
    super.key,
    required this.controller,
    this.initialTab = 0,
  });

  @override
  State<ExcelPreviewScreen> createState() => _ExcelPreviewScreenState();
}

class _ExcelPreviewScreenState extends State<ExcelPreviewScreen> {
  late int _activeSheetIndex;
  bool _isGenerating = false;
  bool _isDownloadingAll = false;
  List<Map<String, dynamic>> _exportHistory = [];
  bool _isLoadingHistory = false;
  bool _hasHistoryError = false;
  String? _historyErrorMessage;
  // ignore: unused_field
  String _userName = 'Logistics User';
  String _userMobile = '';

  @override
  void initState() {
    super.initState();
    _activeSheetIndex = widget.initialTab;
    _loadCachedHistoryAndUserInfo().then((_) {
      _fetchExportHistory();
    });
  }

  @override
  void didUpdateWidget(ExcelPreviewScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.initialTab != widget.initialTab) {
      _activeSheetIndex = widget.initialTab;
    }
  }

  Future<void> _loadCachedHistoryAndUserInfo() async {
    final prefs = await SharedPreferences.getInstance();
    final name = widget.controller.activeUserName ?? prefs.getString('bnf_user_name') ?? 'Logistics User';
    final mobile = widget.controller.activeUserMobile ?? prefs.getString('bnf_user_mobile') ?? '';
    final userKey = BatchProcessingController.resolveUserKey(mobile);
    final owner = prefs.getString('bnf_cache_owner_mobile') ?? '';
    final canReadLegacy = userKey.isEmpty || owner.isEmpty || owner == userKey;
    final exportedKey = BatchProcessingController.scopedStorageKey('bnf_exported_batches', mobile);
    final cached = prefs.getString(exportedKey) ??
        (canReadLegacy && owner == userKey && userKey.isNotEmpty
            ? prefs.getString('bnf_exported_batches')
            : (userKey.isEmpty ? prefs.getString('bnf_exported_batches') : null));
    List<Map<String, dynamic>> cachedList = [];
    if (cached != null && cached.isNotEmpty) {
      try {
        final decoded = jsonDecode(cached) as List<dynamic>;
        cachedList = decoded.map((e) => Map<String, dynamic>.from(e as Map)).toList();
      } catch (_) {}
    }
    if (mounted) {
      setState(() {
        _userName = name;
        _userMobile = mobile;
        if (cachedList.isNotEmpty && _exportHistory.isEmpty) {
          _exportHistory = cachedList;
        }
      });
    }
  }

  Future<void> _loadUserInfo() async {
    await _loadCachedHistoryAndUserInfo();
  }

  Future<void> _fetchExportHistory() async {
    final prefs = await SharedPreferences.getInstance();
    if (!mounted) return;
    final mobile = widget.controller.activeUserMobile ?? prefs.getString('bnf_user_mobile') ?? _userMobile;
    setState(() {
      _isLoadingHistory = true;
      _hasHistoryError = false;
      _historyErrorMessage = null;
    });
    try {
      final history = await widget.controller.geminiService.getExportHistory(
        mobile: mobile,
        sessionToken: widget.controller.sessionToken,
      );
      if (mounted) {
        setState(() {
          _exportHistory = history;
          _isLoadingHistory = false;
          _hasHistoryError = false;
        });
        final exportedKey = BatchProcessingController.scopedStorageKey('bnf_exported_batches', mobile);
        await prefs.setString(exportedKey, jsonEncode(history));
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _isLoadingHistory = false;
          _hasHistoryError = true;
          _historyErrorMessage = e.toString().replaceFirst('Exception: ', '');
        });
      }
    }
  }

  Future<void> _handleDownloadAllUserExports() async {
    final mobile = widget.controller.activeUserMobile;
    if (mobile == null || mobile.trim().isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Please log in with your mobile number to download your exports.')),
      );
      return;
    }

    setState(() => _isDownloadingAll = true);
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Preparing consolidated Excel with all your exported LRs...'),
          duration: Duration(seconds: 2),
        ),
      );
    }

    try {
      final bytes = await widget.controller.geminiService.downloadAllUserExports(
        mobile,
        sessionToken: widget.controller.sessionToken,
      );
      if (bytes != null && bytes.isNotEmpty) {
        final filename = 'All_Exported_LRs_${mobile}_${DateTime.now().millisecondsSinceEpoch}.xlsx';
        final file = await widget.controller.excelService.saveBytesToFile(bytes, customFileName: filename);
        final savedToDownloads = await widget.controller.excelService.saveFileToDownloads(file.path, targetFileName: filename);
        final displayPath = savedToDownloads ?? file.path;

        if (mounted) {
          widget.controller.setLastExportedPath(file.path);
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(
              content: Text('Saved: ${displayPath.split(RegExp(r"[/\\]")).last}'),
              backgroundColor: const Color(0xFF16A34A),
              duration: const Duration(seconds: 4),
              action: SnackBarAction(
                label: 'OPEN',
                textColor: Colors.white,
                onPressed: () => widget.controller.openLastExport(),
              ),
            ),
          );
        }
      } else {
        if (mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            const SnackBar(
              content: Text('Failed to download consolidated exports from server.'),
              backgroundColor: Colors.red,
            ),
          );
        }
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('Error downloading all exports: $e'),
            backgroundColor: Colors.red,
          ),
        );
      }
    } finally {
      if (mounted) setState(() => _isDownloadingAll = false);
    }
  }

  Future<void> _downloadHistoryFile(Map<String, dynamic> exportItem) async {
    final filename = exportItem['filename']?.toString() ??
        exportItem['file_name']?.toString() ??
        ExcelService.formatLRReportFilename();
    final downloadUrl = exportItem['download_url']?.toString() ?? '/api/download-export/$filename';

    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('Downloading $filename...'),
          duration: const Duration(seconds: 1),
        ),
      );
    }

    final prefs = await SharedPreferences.getInstance();
    final userToken = widget.controller.sessionToken ?? prefs.getString('bnf_user_token');
    final bytes = await widget.controller.geminiService.downloadExportedFile(
      downloadUrl,
      sessionToken: userToken,
    );
    if (bytes != null && bytes.isNotEmpty) {
      final file = await widget.controller.excelService.saveBytesToFile(
        bytes,
        customFileName: filename,
      );
      final savedToDownloads = await widget.controller.excelService.saveFileToDownloads(
        file.path,
        targetFileName: filename,
      );
      final displayPath = savedToDownloads ?? file.path;
      if (mounted) {
        widget.controller.setLastExportedPath(file.path);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('Saved: ${displayPath.split(RegExp(r"[/\\]")).last}'),
            backgroundColor: const Color(0xFF16A34A),
            duration: const Duration(seconds: 4),
            action: SnackBarAction(
              label: 'OPEN',
              textColor: Colors.white,
              onPressed: () => widget.controller.openLastExport(),
            ),
          ),
        );
      }
    } else {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('Failed to download Excel file from server.'),
            backgroundColor: Colors.red,
          ),
        );
      }
    }
  }

  @override
  void dispose() {
    super.dispose();
  }

  // The exact 58 columns of GTInfiniti BNF GR Import format
  final List<String> _headers = ExcelService.lrFormat58Headers;

  String _getCellValue(BatchItem item, String header) {
    final rec = Map<String, String>.from(item.record);
    MasterDataService.normalizeUnicharmCustomer(rec, rawText: item.rawOcrText);

    String res = '';
    if (header == 'branchrefcode' || header == 'Branch') {
      final cnt = (rec['Counter'] ?? rec['Counter name'] ?? rec['counter'] ?? rec['Countername'] ?? '').trim();
      final mapped = MasterDataService.instance.getBranchNameForCounter(cnt);
      if (mapped.isNotEmpty) {
        res = mapped;
      } else {
        final rawBr = (rec['Branch'] ?? rec['branchrefcode'] ?? '').trim();
        res = (rawBr.isNotEmpty && rawBr != cnt) ? rawBr : '';
      }
    } else if (header == 'packing' || header == 'Packing') {
      res = 'Box';
    } else if (header == 'custrefcode' || header == 'CustomerRefcode' || header == 'staxpaidby' || header == 'dlvtype' || header == 'DeliveryType' || header == 'pmark' || header == 'PMark') {
      res = '';
    } else if (header == 'Customer Name *' || header == 'Customer') {
      final directCust = (rec['Customer Name *'] ?? rec['Customer Name'] ?? rec['Customer'] ?? rec['customer_name'] ?? rec['customer'] ?? '').trim();
      if (directCust.isNotEmpty) {
        res = directCust;
      } else if (!rec.containsKey('Customer Name *')) {
        res = (rec['cngr *'] ?? rec['cngr'] ?? '').trim();
      }
    } else if (header == 'Origen') {
      res = ExcelService.stripStateCodeSuffix((rec['orgrefcode'] ?? rec['Origen'] ?? rec['from'] ?? rec['origin'] ?? '').trim());
    } else if (header == 'Destination') {
      res = ExcelService.stripStateCodeSuffix((rec['destrefcode'] ?? rec['Destination'] ?? rec['to'] ?? rec['destination'] ?? '').trim());
    } else if (header == 'PickupPoint') {
      final pp = (rec['PickupPoint'] ?? rec['pickup_point'] ?? rec['pickuppoint'] ?? '').trim();
      res = ExcelService.stripStateCodeSuffix(pp.isNotEmpty ? pp : (rec['orgrefcode'] ?? rec['Origen'] ?? rec['from'] ?? rec['origin'] ?? '').trim());
    } else if (header == 'DeliveryPoint') {
      final dp = (rec['DeliveryPoint'] ?? rec['delivery_point'] ?? rec['deliverypoint'] ?? '').trim();
      res = ExcelService.stripStateCodeSuffix(dp.isNotEmpty ? dp : (rec['destrefcode'] ?? rec['Destination'] ?? rec['to'] ?? rec['destination'] ?? '').trim());
    } else if (header == 'FTL') {
      final rawFtl = (rec['FTL'] ?? rec['ftl'] ?? rec['full_truck_load'] ?? rec['full truck load'] ?? '').trim();
      res = rawFtl.toUpperCase() == 'FTL' ? 'F' : (rawFtl.isEmpty ? 'N' : rawFtl);
    } else if (header == 'EwayBillDate' || header == 'ewaybilldt') {
      final ewd = (rec['EwayBillDate'] ?? rec['ewaybilldate'] ?? rec['ewaybilldt'] ?? rec['grdt *'] ?? rec['grdt'] ?? rec['date'] ?? '').trim();
      res = ewd;
    } else if (header == 'goods' || header == 'Goods') {
      final gRaw = (rec['goods'] ?? rec['Goods'] ?? '').trim();
      final isManualGoods = rec['_goods_manual'] == 'true' || rec['is_verified'] == 'true';
      final matchedG = MasterDataService.instance.matchValidGoods(gRaw);
      res = (matchedG != null && matchedG.isNotEmpty) ? matchedG : (isManualGoods ? gRaw : '');
    } else if (header == 'Vehicle Type *' || header == 'VehicleTypeName') {
      res = (rec['VehicleTypeName'] ?? rec['Vehicle Type *'] ?? rec['Vehicle Type'] ?? rec['vehtype'] ?? '').trim();
    } else if (header == 'GrNo') {
      res = (rec['GrNo'] ?? rec['grno (*)'] ?? rec['grno'] ?? rec['LR No *'] ?? rec['lrno'] ?? '').trim();
    } else if (header == 'GrDate') {
      res = (rec['GrDate'] ?? rec['grdt *'] ?? rec['grdt'] ?? rec['date'] ?? '').trim();
    } else if (header == 'CustomerDepartment') {
      res = (rec['CustomerDepartment'] ?? rec['Depatment Name'] ?? rec['Department Name'] ?? rec['department'] ?? '').trim();
    } else if (header == 'Countername') {
      res = (rec['Countername'] ?? rec['Counter name'] ?? rec['Counter'] ?? rec['counter'] ?? '').trim();
    } else if (header == 'Consignor') {
      res = (rec['Consignor'] ?? rec['cngr *'] ?? rec['cngr'] ?? '').trim();
    } else if (header == 'ConsignorGST') {
      res = (rec['ConsignorGST'] ?? rec['cngrgstno *'] ?? rec['cngrgstno'] ?? '').trim();
    } else if (header == 'Consignee') {
      res = (rec['Consignee'] ?? rec['cnge *'] ?? rec['cnge'] ?? '').trim();
    } else if (header == 'ConsigneeGST') {
      res = (rec['ConsigneeGST'] ?? rec['cngegstno *'] ?? rec['cngegstno'] ?? '').trim();
    } else if (header == 'ProductName') {
      res = (rec['ProductName'] ?? rec['product_type'] ?? rec['Product Type'] ?? rec['productcode'] ?? '').trim();
      if (res.isEmpty) res = 'Surface-FTL';
    } else if (header == 'VehicleNo') {
      res = (rec['VehicleNo'] ?? rec['Vehicle No *'] ?? rec['vehno'] ?? '').trim();
    } else if (header == 'DriverName') {
      res = (rec['DriverName'] ?? rec['Driver Name *'] ?? rec['driver'] ?? '').trim();
    } else if (header == 'DriverMobileNo') {
      res = (rec['DriverMobileNo'] ?? rec['Mobile no   *'] ?? rec['mobile'] ?? '').trim();
    } else if (header == 'DrivingLicenseNo') {
      res = (rec['DrivingLicenseNo'] ?? rec['Liscense No *'] ?? rec['license'] ?? '').trim();
    } else if (header == 'Freight') {
      res = (rec['Freight'] ?? rec['freight  *'] ?? rec['freight'] ?? '').trim();
    } else if (header == 'OtherAmount') {
      res = (rec['OtherAmount'] ?? rec['oamount'] ?? '').trim();
    } else if (header == 'CollectionBranch') {
      res = (rec['CollectionBranch'] ?? rec['collectionstncode'] ?? rec['orgrefcode'] ?? rec['Origen'] ?? rec['from'] ?? '').trim();
    } else if (header == 'PCS') {
      res = (rec['PCS'] ?? rec['pckgs'] ?? rec['bookedpckgs'] ?? rec['pkgs'] ?? '').trim();
    } else if (header == 'OrderWeight') {
      res = (rec['OrderWeight'] ?? rec['Order Weight'] ?? '').trim();
    } else if (header == 'ActualWeight') {
      res = (rec['ActualWeight'] ?? rec['aweight'] ?? rec['bookedaweight'] ?? '').trim();
    } else if (header == 'ChargableWeight') {
      res = (rec['ChargableWeight'] ?? rec['cweight'] ?? rec['bookedcweight'] ?? '').trim();
    } else if (header == 'ContractWeight') {
      res = (rec['ContractWeight'] ?? rec['Contract wt'] ?? '').trim();
    } else if (header == 'ExtraMt') {
      res = (rec['ExtraMt'] ?? rec['Extra Mt'] ?? '').trim();
    } else if (header == 'InvoiceNo') {
      res = (rec['InvoiceNo'] ?? rec['invoiceno'] ?? '').trim();
    } else if (header == 'InvoieDate') {
      res = (rec['InvoieDate'] ?? rec['invoiedt'] ?? '').trim();
    } else if (header == 'ValueOfGoods') {
      res = (rec['ValueOfGoods'] ?? rec['valgoods'] ?? '').trim();
    } else if (header == 'Valid Upto' || header == 'ValidUpto') {
      final ewbRaw = (rec['Valid Upto'] ?? rec['ValidUpto'] ?? rec['validupto'] ?? rec['ewb valid upto'] ?? rec['ewb_valid_upto'] ?? '').trim();
      return ExcelService.sanitizeEwbValidUptoOrList(ewbRaw);
    } else if (header == 'Valid Up to *' || header == 'DrivingValidUpto') {
      final dlRaw = (rec['DrivingValidUpto'] ?? rec['Valid Up to *'] ?? rec['Valid Up to'] ?? rec['valid_up_to'] ?? rec['dl_valid_till'] ?? rec['license_valid'] ?? rec['valid_upto'] ?? '').trim();
      return dlRaw.isNotEmpty ? ExcelService.formatToDdMmYyyy(dlRaw) : '';
    } else if (header == 'Loading Start date *' || header == 'LoadingStartDate') {
      return BatchItem.resolveLoadingStartDate(rec);
    } else if (header == 'Transit Days' || header == 'TransitDays') {
      return BatchItem.resolveTransitDays(rec);
    } else if (header == 'ExpectedDeliveryDate') {
      return BatchItem.resolveExpectedDeliveryDate(rec);
    } else if (header == 'OrderDate') {
      final rawOd = (rec['OrderDate'] ?? rec['Order Date'] ?? rec['order_date'] ?? rec['orderdate'] ?? rec['orderdt'] ?? '').trim();
      return rawOd.isNotEmpty ? BatchItem.sanitizeDate(rawOd) : '';
    } else if (header == 'LoadingTime') {
      final rawLt = (rec['LoadingTime'] ?? rec['Loading Time'] ?? rec['loading_time'] ?? rec['loadingtime'] ?? '').trim();
      return BatchItem.formatTimeHhMm(rawLt);
    } else if (header == 'ShipmentNo') {
      res = (rec['ShipmentNo'] ?? rec['Shipment No'] ?? rec['shipment_no'] ?? rec['shipmentno'] ?? '').trim();
    } else if (header == 'Reference') {
      res = (rec['Reference'] ?? rec['reference'] ?? rec['Ref'] ?? rec['ref_no'] ?? '').trim();
    } else if (header == 'OrderNo') {
      res = (rec['OrderNo'] ?? rec['Order No'] ?? rec['order_no'] ?? rec['orderno'] ?? '').trim();
    } else if (rec.containsKey(header)) {
      res = rec[header] ?? '';
    } else {
      final cleanHeader = header.replaceAll(RegExp(r'[^a-zA-Z0-9]'), '').toLowerCase();
      for (final entry in rec.entries) {
        final cleanKey = entry.key.replaceAll(RegExp(r'[^a-zA-Z0-9]'), '').toLowerCase();
        if (cleanKey == cleanHeader) {
          res = entry.value;
          break;
        }
      }
      if (res.isEmpty && header == 'BNF LR No') {
        res = rec['BNF LR No'] ?? rec['bnf lr no'] ?? rec['bnflrno'] ?? rec['bnflr'] ?? '';
      }
    }

    // Format all date values strictly to DD-MM-YYYY in the Excel Preview section
    const dateHeaders = {
      'grdt *', 'grdt', 'stockdt', 'stockdt ', 'Loading Start date *',
      'invoiedt', 'Valid Upto', 'Valid Up to *', 'GrDate', 'LoadingStartDate',
      'InvoieDate', 'DrivingValidUpto', 'EwayBillDate', 'ewaybilldt', 'ewaybilldate',
      'ExpectedDeliveryDate', 'Expected Delivery Date', 'OrderDate', 'Order Date', 'orderdt'
    };
    if (dateHeaders.contains(header) && res.isNotEmpty) {
      if (header == 'invoiedt' || header == 'InvoieDate' || header == 'EwayBillDate' || header == 'ewaybilldt' || header == 'ewaybilldate') {
        return ExcelService.formatDateOrListToDdMmYyyy(res);
      }
      if (header == 'Valid Upto') {
        return ExcelService.sanitizeEwbValidUptoOrList(res);
      }
      return ExcelService.formatToDdMmYyyy(res);
    }
    return res;
  }

  void _confirmAndGenerateExcel() {
    final allItems = widget.controller.items;
    final allVerifiedItems = allItems.where((i) => i.isVerified).toList();
    final unexportedVerified = widget.controller.getExportableVerifiedItems(
      includeAlreadyExported: false,
    );
    final unverifiedCount = allItems.where((i) => !i.isVerified).length;

    if (allVerifiedItems.isEmpty) {
      showDialog<void>(
        context: context,
        builder: (ctx) => AlertDialog(
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
          title: const Row(
            children: [
              Icon(Icons.warning_amber_rounded, color: Color(0xFFD97706), size: 24),
              SizedBox(width: 8),
              Text('Download Excel', style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16)),
            ],
          ),
          content: const Text(
            'No verified LRs available for download.',
            style: TextStyle(fontSize: 14),
          ),
          actions: [
            FilledButton(
              style: FilledButton.styleFrom(backgroundColor: const Color(0xFF0284C7)),
              onPressed: () => Navigator.of(ctx).pop(),
              child: const Text('OK'),
            ),
          ],
        ),
      );
      return;
    }

    final isReExport = unexportedVerified.isEmpty;
    final exportTargets = isReExport ? allVerifiedItems : unexportedVerified;
    final verifiedCount = exportTargets.length;

    final String dialogTitle;
    final String confirmLabel;
    final String message;
    if (isReExport) {
      dialogTitle = 'Re-Export Verified LRs?';
      confirmLabel = 'Re-Export ($verifiedCount LRs)';
      message = unverifiedCount > 0
          ? 'All $verifiedCount verified LR(s) have already been exported to Excel.\n\nDo you want to re-export them again?\n\nNote: $unverifiedCount Unverified LR(s) will be excluded because mandatory (*) fields are not complete.'
          : 'All $verifiedCount verified LR(s) have already been exported to Excel.\n\nDo you want to re-export them again?';
    } else {
      dialogTitle = 'Generate Excel';
      confirmLabel = 'Generate ($verifiedCount LRs)';
      message = unverifiedCount > 0
          ? 'Generate Excel with $verifiedCount Verified consignment note(s)?\n\nNote: $unverifiedCount Unverified LR(s) will be excluded because mandatory (*) fields are not complete.'
          : 'Are you sure you want to generate the Excel sheet with $verifiedCount verified consignment note(s)?';
    }

    showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        title: Text(dialogTitle, style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 16)),
        content: Text(message, style: const TextStyle(fontSize: 14)),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(),
            child: const Text('Cancel'),
          ),
          FilledButton(
            style: FilledButton.styleFrom(backgroundColor: const Color(0xFF059669)),
            onPressed: () {
              Navigator.of(ctx).pop();
              _handleGenerateExcel(exportTargets, unverifiedCount: unverifiedCount);
            },
            child: Text(confirmLabel),
          ),
        ],
      ),
    );
  }

  Future<void> _handleGenerateExcel(
    List<BatchItem> items, {
    int unverifiedCount = 0,
  }) async {
    setState(() => _isGenerating = true);

    try {
      final prefs = await SharedPreferences.getInstance();
      final userName = widget.controller.activeUserName ??
          prefs.getString('bnf_user_name') ??
          'Logistics User';
      final userMobile = widget.controller.activeUserMobile ??
          prefs.getString('bnf_user_mobile') ??
          '';
      final userToken = widget.controller.sessionToken ??
          prefs.getString('bnf_user_token');

      if (items.isEmpty) return;
      final exportTime = DateTime.now();
      final exportIso = exportTime.toIso8601String();
      final docs = items.map((i) {
        return {
          'filename': i.fileName,
          'document_title': 'Consignment Note',
          'data': Map<String, String>.from(i.record),
          'created_at': i.createdAt.toIso8601String(),
          'edited_at': i.editedAt?.toIso8601String(),
          'exported_at': exportIso,
          'edit_history': i.editHistory,
        };
      }).toList();

      Map<String, dynamic> result;

      if (widget.controller.useGeminiBackend) {
        result = await widget.controller.geminiService.exportExcelWithSnapshot(
          documents: docs,
          formatType: 'gr_bnf_49',
          userName: userName,
          userMobile: userMobile,
          sessionToken: userToken,
        );

        if (result['success'] == true) {
          final downloadUrl = result['download_url']?.toString();
          final filename = result['filename']?.toString() ?? ExcelService.formatLRReportFilename();

          String? savedFilePath;
          // Download generated Excel file from server directly to device storage
          if (downloadUrl != null && downloadUrl.isNotEmpty) {
            final bytes = await widget.controller.geminiService.downloadExportedFile(
              downloadUrl,
              sessionToken: userToken,
            );
            if (bytes != null && bytes.isNotEmpty) {
              final file = await widget.controller.excelService.saveBytesToFile(
                bytes,
                customFileName: filename,
              );
              savedFilePath = file.path;
              // Also copy to public Downloads directory
              final publicDlPath = await widget.controller.excelService.saveFileToDownloads(
                savedFilePath,
                targetFileName: filename,
              );
              if (publicDlPath != null) {
                savedFilePath = publicDlPath;
              }
              widget.controller.setLastExportedPath(savedFilePath);
            }
          }

          // Fallback: If network download failed, generate locally via ExcelService with grBnf schema
          if (savedFilePath == null) {
            savedFilePath = await widget.controller.exportToExcel(schema: DocumentSchema.grBnf, itemsToExport: items);
            if (savedFilePath != null) {
              await widget.controller.excelService.saveFileToDownloads(
                savedFilePath,
                targetFileName: filename,
              );
            }
          }

          result['local_path'] = savedFilePath;
        }
      } else {
        // Fallback to local on-device export with 49-column BNF schema
        final filePath = await widget.controller.exportToExcel(schema: DocumentSchema.grBnf, itemsToExport: items);
        final defaultFilename = filePath?.split(RegExp(r'[/\\]')).last ?? ExcelService.formatLRReportFilename();
        if (filePath != null) {
          await widget.controller.excelService.saveFileToDownloads(
            filePath,
            targetFileName: defaultFilename,
          );
        }
        result = {
          'success': filePath != null,
          'filename': defaultFilename,
          'total_lrs': items.length,
          'exported_by': userName,
          'user_mobile': userMobile,
          'generated_on': exportIso,
          'exported_at': exportIso,
          'file_size_kb': 28.5,
          'local_path': filePath,
        };
      }

      if (!mounted) return;

      if (result['success'] == true) {
        await widget.controller.markItemsAsExported(
          items.map((i) => i.id).toList(),
          exportedAt: exportTime,
        );

        final enrichedResult = Map<String, dynamic>.from(result);
        enrichedResult['total_lrs'] ??= items.length;
        enrichedResult['unverified_excluded'] = unverifiedCount;
        enrichedResult['exported_by'] ??= userName;
        enrichedResult['user_name'] ??= userName;
        enrichedResult['user_mobile'] ??= userMobile;
        enrichedResult['generated_on'] ??= exportIso;
        enrichedResult['exported_at'] ??= exportIso;
        enrichedResult['sha256'] = ExcelGeneratedScreen.deriveAuditSha256(enrichedResult);

        if (!mounted) return;
        Navigator.of(context).push(
          MaterialPageRoute(
            builder: (_) => ExcelGeneratedScreen(
              exportResult: enrichedResult,
              controller: widget.controller,
              exportedItems: items,
            ),
          ),
        );
      } else {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(result['error']?.toString() ?? 'Excel generation failed.'),
            backgroundColor: Colors.red,
          ),
        );
      }
    } catch (e, stack) {
      debugPrint('Error generating Excel: $e\n$stack');
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('Error generating Excel: $e'),
            backgroundColor: Colors.red,
            duration: const Duration(seconds: 4),
          ),
        );
      }
    } finally {
      if (mounted) setState(() => _isGenerating = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final allItems = widget.controller.items;
    final verifiedItems = allItems.where((i) => i.isVerified).toList();

    return Scaffold(
      backgroundColor: const Color(0xFFF8FAFC),
      appBar: AppBar(
        titleSpacing: 14,
        title: Text(_activeSheetIndex == 1 ? 'History' : 'Excel Preview', style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 16)),
        actions: const [],
      ),
      body: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          // Sheet Tabs Switcher (Only visible in Excel Preview section, removed from History section)
          if (_activeSheetIndex == 0)
            Container(
              padding: const EdgeInsets.fromLTRB(14, 8, 14, 8),
              decoration: const BoxDecoration(
                color: Colors.white,
                border: Border(bottom: BorderSide(color: Color(0xFFE2E8F0))),
              ),
              child: Row(
                children: [
                  FilledButton.icon(
                    onPressed: () {
                      setState(() {
                        _activeSheetIndex = 0;
                      });
                    },
                    icon: const Icon(Icons.table_view_outlined, size: 15),
                    label: const Text(
                      'Sheet 1: BNF Import Format (58 Columns)',
                      style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold),
                    ),
                    style: FilledButton.styleFrom(
                      backgroundColor: const Color(0xFF0284C7),
                      foregroundColor: Colors.white,
                      elevation: 1,
                      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                    ),
                  ),
                  const Spacer(),
                  Chip(
                    key: const Key('excel_preview_record_count_chip'),
                    label: Text('${verifiedItems.length} LRs', style: const TextStyle(fontSize: 10, fontWeight: FontWeight.bold)),
                    backgroundColor: const Color(0xFFE0F2FE),
                    side: BorderSide.none,
                    padding: EdgeInsets.zero,
                    visualDensity: VisualDensity.compact,
                  ),
                ],
              ),
            ),

          Expanded(
            child: _activeSheetIndex == 0
                ? _buildSheet1BnfTable(verifiedItems)
                : _buildSheet2AuditTable(allItems),
          ),

          // Bottom Action Bar: Generate Excel only when on Sheet 0 (Excel Preview) and verifiedItems is not empty
          // if (_activeSheetIndex == 0 && verifiedItems.isNotEmpty)
          //   Container(
          //     padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
          //     decoration: BoxDecoration(
          //       color: Colors.white,
          //       boxShadow: [
          //         BoxShadow(
          //           color: Colors.black.withAlpha(15),
          //           blurRadius: 8,
          //           offset: const Offset(0, -2),
          //         ),
          //       ],
          //     ),
          //     child: SafeArea(
          //       child: SizedBox(
          //         width: double.infinity,
          //         child: FilledButton.icon(
          //           onPressed: _isGenerating ? null : _confirmAndGenerateExcel,
          //           icon: _isGenerating
          //               ? const SizedBox(
          //                   width: 18,
          //                   height: 18,
          //                   child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
          //                 )
          //               : const Icon(Icons.table_chart_outlined, size: 18),
          //           label: Text(
          //             _isGenerating
          //                 ? 'Generating Excel...'
          //                 : 'Generate Excel (${verifiedItems.length} LRs)',
          //             style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 14),
          //             overflow: TextOverflow.ellipsis,
          //           ),
          //           style: FilledButton.styleFrom(
          //             backgroundColor: const Color(0xFF0284C7), // sky-600
          //             foregroundColor: Colors.white,
          //             padding: const EdgeInsets.symmetric(vertical: 14),
          //             shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
          //             elevation: 2,
          //           ),
          //         ),
          //       ),
          //     ),
          //   ),
        ],
      ),
      bottomNavigationBar: StepIndicatorBar(currentStep: 10, controller: widget.controller),
    );
  }

  Widget _buildSheet1BnfTable(List<BatchItem> items) {
    if (items.isEmpty) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(32),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                width: 56,
                height: 56,
                decoration: const BoxDecoration(
                  color: Color(0xFFFEF3C7),
                  shape: BoxShape.circle,
                ),
                child: const Icon(Icons.info_outline, color: Color(0xFFD97706), size: 28),
              ),
              const SizedBox(height: 14),
              const Text(
                'No Verified LRs Available',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold, color: Color(0xFF0F172A)),
              ),
              const SizedBox(height: 6),
              const Text(
                'Only verified consignments appear in Preview LR.\nPlease review and verify pending LRs from the LR List first.',
                style: TextStyle(fontSize: 12, color: Color(0xFF64748B), height: 1.4),
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: 16),
              FilledButton.icon(
                onPressed: () => Navigator.of(context).pop(),
                icon: const Icon(Icons.arrow_back, size: 16),
                label: const Text('Back to LR List'),
                style: FilledButton.styleFrom(
                  backgroundColor: const Color(0xFF0284C7),
                ),
              ),
            ],
          ),
        ),
      );
    }

    return SingleChildScrollView(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          // Sheet 1 Header Toolbar
          Container(
            width: double.infinity,
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            decoration: const BoxDecoration(
              color: Colors.white,
              border: Border(bottom: BorderSide(color: Color(0xFFE2E8F0))),
            ),
            child: Row(
              children: [
                Container(
                  width: 36,
                  height: 36,
                  decoration: BoxDecoration(
                    color: const Color(0xFFE0F2FE),
                    borderRadius: BorderRadius.circular(8),
                  ),
                  child: const Icon(Icons.table_chart, color: Color(0xFF0284C7), size: 20),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          const Flexible(
                            child: Text(
                              'Sheet 1: BNF Import Format (58 Columns)',
                              style: TextStyle(fontSize: 13, fontWeight: FontWeight.bold, color: Color(0xFF0F172A)),
                              overflow: TextOverflow.ellipsis,
                            ),
                          ),
                          const SizedBox(width: 6),
                          Container(
                            padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                            decoration: BoxDecoration(
                              color: const Color(0xFFE0F2FE),
                              borderRadius: BorderRadius.circular(10),
                            ),
                            child: const Text(
                              '58 Columns',
                              style: TextStyle(fontSize: 10, fontWeight: FontWeight.bold, color: Color(0xFF0369A1)),
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 2),
                      const Text(
                        'Consignment data preview ready to export to Excel (.xlsx)',
                        style: TextStyle(fontSize: 11, color: Colors.blueGrey),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),

          const SizedBox(height: 12),
          // Scrollable 52-Column Data Table (Full BNF Format)
          SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              padding: const EdgeInsets.symmetric(horizontal: 16),
              child: DataTable(
                headingRowColor: WidgetStateProperty.all(const Color(0xFF0F172A)),
                headingTextStyle: const TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 11),
                dataRowMinHeight: 42,
                dataRowMaxHeight: 50,
                columnSpacing: 14,
                horizontalMargin: 10,
                columns: [
                  const DataColumn(label: Text('#')),
                  ..._headers.map((h) => DataColumn(label: Text(h))),
                ],
                rows: List.generate(items.length, (rowIdx) {
                  final item = items[rowIdx];
                  return DataRow(
                    color: WidgetStateProperty.resolveWith<Color?>((states) {
                      return rowIdx.isEven ? const Color(0xFFF8FAFC) : Colors.white;
                    }),
                    cells: [
                      DataCell(
                        Row(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Text('${rowIdx + 1}', style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 11)),
                            if (item.isFallbackOcr) ...[
                              const SizedBox(width: 4),
                              const Tooltip(
                                message: 'Fallback results',
                                child: Icon(Icons.warning_amber_rounded, size: 14, color: Color(0xFFD97706)),
                              ),
                            ],
                          ],
                        ),
                      ),
                      ..._headers.map((h) {
                        final val = _getCellValue(item, h);
                        return DataCell(
                          Text(
                            val.isEmpty ? '—' : val,
                            style: TextStyle(
                              fontSize: 11,
                              color: val.isEmpty ? Colors.grey.shade400 : Colors.black87,
                            ),
                          ),
                        );
                      }),
                    ],
                  );
                }),
              ),
            ),
          const SizedBox(height: 20),
        ],
      ),
    );
  }

  Widget _buildSheet2AuditTable(List<BatchItem> items) {
    return SingleChildScrollView(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          _buildExportHistorySection(),
        ],
      ),
    );
  }
  Widget _buildExportHistorySection() {
    return Container(
      margin: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: const Color(0xFFE2E8F0)),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withAlpha(8),
            blurRadius: 6,
            offset: const Offset(0, 2),
          ),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          // Header
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
            decoration: const BoxDecoration(
              color: Color(0xFFF8FAFC),
              borderRadius: BorderRadius.vertical(top: Radius.circular(15)),
              border: Border(bottom: BorderSide(color: Color(0xFFE2E8F0))),
            ),
            child: Row(
              children: [
                Container(
                  width: 32,
                  height: 32,
                  decoration: BoxDecoration(
                    color: const Color(0xFFDCFCE7),
                    borderRadius: BorderRadius.circular(8),
                  ),
                  child: const Icon(Icons.table_chart_rounded, color: Color(0xFF16A34A), size: 18),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          const Text(
                            'Generated Excel Exports History',
                            style: TextStyle(fontSize: 13, fontWeight: FontWeight.bold, color: Color(0xFF0F172A)),
                          ),
                          const SizedBox(width: 8),
                          Container(
                            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 1.5),
                            decoration: BoxDecoration(
                              color: const Color(0xFFDCFCE7),
                              borderRadius: BorderRadius.circular(12),
                            ),
                            child: Text(
                              '${_exportHistory.length} Exports',
                              style: const TextStyle(fontSize: 10, fontWeight: FontWeight.bold, color: Color(0xFF15803D)),
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 2),
                      const Text(
                        'History of generated Excel workbooks • Auto-purged after 30 days',
                        style: TextStyle(fontSize: 10, color: Colors.blueGrey),
                      ),
                    ],
                  ),
                ),
                IconButton(
                  icon: const Icon(Icons.refresh, size: 18),
                  color: const Color(0xFF0284C7),
                  tooltip: 'Refresh Export History',
                  onPressed: _fetchExportHistory,
                ),
              ],
            ),
          ),

          // Download All My Exported LRs Action Bar
          if (_exportHistory.isNotEmpty)
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
              color: const Color(0xFFF0FDF4),
              child: Row(
                children: [
                  const Icon(Icons.cloud_download_outlined, size: 16, color: Color(0xFF16A34A)),
                  const SizedBox(width: 8),
                  const Expanded(
                    child: Text(
                      'Download all of your exported LRs as a single Excel file',
                      style: TextStyle(fontSize: 11, color: Color(0xFF166534), fontWeight: FontWeight.w500),
                    ),
                  ),
                  FilledButton.icon(
                    onPressed: _isDownloadingAll ? null : _handleDownloadAllUserExports,
                    icon: _isDownloadingAll
                        ? const SizedBox(
                            width: 12,
                            height: 12,
                            child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                          )
                        : const Icon(Icons.download_rounded, size: 14),
                    label: Text(
                      _isDownloadingAll ? 'Downloading...' : 'Download All (.xlsx)',
                      style: const TextStyle(fontSize: 11, fontWeight: FontWeight.bold),
                    ),
                    style: FilledButton.styleFrom(
                      backgroundColor: const Color(0xFF0284C7),
                      foregroundColor: Colors.white,
                      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 0),
                      minimumSize: const Size(0, 32),
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                      tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                    ),
                  ),
                ],
              ),
            ),

          // Content
          if (_isLoadingHistory)
            const Padding(
              padding: EdgeInsets.symmetric(vertical: 24),
              child: Center(
                child: SizedBox(
                  width: 24,
                  height: 24,
                  child: CircularProgressIndicator(strokeWidth: 2.5),
                ),
              ),
            )
          else if (_hasHistoryError && _exportHistory.isEmpty)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 32, horizontal: 20),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  const Icon(Icons.wifi_off_rounded, size: 36, color: Color(0xFFDC2626)),
                  const SizedBox(height: 8),
                  const Text(
                    'Failed to load export history',
                    style: TextStyle(fontSize: 13, fontWeight: FontWeight.bold, color: Color(0xFF0F172A)),
                  ),
                  const SizedBox(height: 4),
                  Text(
                    _historyErrorMessage ?? 'Could not connect to server. Please try again.',
                    textAlign: TextAlign.center,
                    style: const TextStyle(fontSize: 11, color: Color(0xFF64748B)),
                  ),
                  const SizedBox(height: 12),
                  FilledButton.icon(
                    onPressed: _fetchExportHistory,
                    icon: const Icon(Icons.refresh, size: 14),
                    label: const Text('Retry', style: TextStyle(fontSize: 12)),
                    style: FilledButton.styleFrom(
                      backgroundColor: const Color(0xFF0284C7),
                      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
                      minimumSize: const Size(0, 32),
                    ),
                  ),
                ],
              ),
            )
          else if (_exportHistory.isEmpty)
            const Padding(
              padding: EdgeInsets.symmetric(vertical: 24, horizontal: 16),
              child: Center(
                child: Text(
                  'No Excel exports generated yet.',
                  textAlign: TextAlign.center,
                  style: TextStyle(fontSize: 12, color: Colors.grey),
                ),
              ),
            )
          else
            ListView.separated(
              shrinkWrap: true,
              physics: const NeverScrollableScrollPhysics(),
              itemCount: _exportHistory.length,
              separatorBuilder: (_, _) => const Divider(height: 1, color: Color(0xFFF1F5F9)),
              itemBuilder: (context, idx) {
                final item = _exportHistory[idx];
                final filename = item['filename']?.toString() ??
                    item['file_name']?.toString() ??
                    'LR_Report.xlsx';
                final timestamp = item['timestamp']?.toString() ??
                    item['generated_on']?.toString() ??
                    item['created_at']?.toString() ??
                    '';
                final user = item['user']?.toString() ??
                    item['exported_by']?.toString() ??
                    item['user_name']?.toString() ??
                    'Logistics User';
                final mobile = item['mobile']?.toString() ?? item['user_mobile']?.toString() ?? '';
                final lrCount = item['lr_count'] ?? item['total_lrs'] ?? 1;

                return Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          const Icon(Icons.description_outlined, size: 16, color: Color(0xFF16A34A)),
                          const SizedBox(width: 6),
                          Expanded(
                            child: Text(
                              filename,
                              style: const TextStyle(fontWeight: FontWeight.bold, fontSize: 12, color: Color(0xFF0F172A)),
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                            ),
                          ),
                          Container(
                            padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                            decoration: BoxDecoration(
                              color: const Color(0xFFE0F2FE),
                              borderRadius: BorderRadius.circular(6),
                            ),
                            child: Text(
                              '$lrCount LRs',
                              style: const TextStyle(fontSize: 10, fontWeight: FontWeight.bold, color: Color(0xFF0284C7)),
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 6),
                      Row(
                        children: [
                          const Icon(Icons.access_time, size: 12, color: Colors.grey),
                          const SizedBox(width: 4),
                          Text(
                            timestamp,
                            style: const TextStyle(fontSize: 10.5, color: Color(0xFF64748B)),
                          ),
                          const SizedBox(width: 12),
                          const Icon(Icons.person_outline, size: 12, color: Colors.grey),
                          const SizedBox(width: 4),
                          Expanded(
                            child: Text(
                              '$user${mobile.isNotEmpty ? ' ($mobile)' : ''}',
                              style: const TextStyle(fontSize: 10.5, color: Color(0xFF64748B)),
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 8),
                      Row(
                        children: [
                          Container(
                            padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                            decoration: BoxDecoration(
                              color: const Color(0xFFF1F5F9),
                              borderRadius: BorderRadius.circular(4),
                            ),
                            child: const Text(
                              'Retained: 30 Days',
                              style: TextStyle(fontSize: 9.5, color: Color(0xFF64748B), fontWeight: FontWeight.w500),
                            ),
                          ),
                          const Spacer(),
                          FilledButton.icon(
                            onPressed: () => _downloadHistoryFile(item),
                            icon: const Icon(Icons.download_rounded, size: 14),
                            label: const Text('Download Excel', style: TextStyle(fontSize: 11, fontWeight: FontWeight.bold)),
                            style: FilledButton.styleFrom(
                              backgroundColor: const Color(0xFF16A34A),
                              foregroundColor: Colors.white,
                              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 0),
                              minimumSize: const Size(0, 32),
                              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                              tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                              visualDensity: VisualDensity.compact,
                            ),
                          ),
                        ],
                      ),
                    ],
                  ),
                );
              },
            ),
        ],
      ),
    );
  }
}
