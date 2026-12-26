import 'package:flutter/material.dart';
import '../../models/batch_item.dart';
import '../../services/master_data_service.dart';
import '../../state/batch_controller.dart';
import '../widgets/billing_image_viewer.dart';
import '../widgets/date_picker_field_helper.dart';
import '../widgets/inline_searchable_dropdown_field.dart';
import '../widgets/multi_lr_switcher_bar.dart';
import '../widgets/step_indicator_bar.dart';
import 'batch_queue_screen.dart';
import 'edit_bilty_screen.dart';

/// Screen 6: LR Customization & Driver Details
/// Matches Step 6 in Logistics_LR_OCR_Workflow_App_Mockup__1_.png:
/// - Customer & Department (populated from ManiFest.xlsx)
/// - Counter & Vehicle Category (populated from BookingCounterMast.xlsx)
/// - Driver Information (pre-populated from OCR extraction or blank, with "Fetch from Master")
/// - Back and Save & Verify navigation
class CustomizationDriverScreen extends StatefulWidget {
  final BatchItem item;
  final BatchProcessingController controller;

  const CustomizationDriverScreen({
    super.key,
    required this.item,
    required this.controller,
  });

  @override
  State<CustomizationDriverScreen> createState() => _CustomizationDriverScreenState();
}

class _CustomizationDriverScreenState extends State<CustomizationDriverScreen> {
  late final TextEditingController _customerController;
  late final TextEditingController _departmentController;
  late final TextEditingController _counterController;
  late final TextEditingController _productTypeController;
  late final TextEditingController _driverNameController;
  late final TextEditingController _driverMobileController;
  late final TextEditingController _licenseNoController;
  late final TextEditingController _licenseValidController;

  final FocusNode _customerFocusNode = FocusNode();
  final FocusNode _departmentFocusNode = FocusNode();
  final FocusNode _counterFocusNode = FocusNode();
  final FocusNode _productTypeFocusNode = FocusNode();
  final FocusNode _driverNameFocusNode = FocusNode();
  final FocusNode _driverMobileFocusNode = FocusNode();
  final FocusNode _licenseNoFocusNode = FocusNode();
  final FocusNode _licenseValidFocusNode = FocusNode();

  bool _hasValidated = false;
  bool _invalidDepartment = false;
  bool _invalidCounter = false;
  bool _invalidProductType = false;
  bool _isReturning = false;
  String? _appliedAutoConsignorGst;

  final GlobalKey _customerKey = GlobalKey();
  final GlobalKey _counterKey = GlobalKey();
  final GlobalKey _categoryKey = GlobalKey();
  final GlobalKey _driverNameKey = GlobalKey();
  final GlobalKey _driverMobileKey = GlobalKey();
  final GlobalKey _licenseNoKey = GlobalKey();
  final GlobalKey _licenseValidKey = GlobalKey();

  String _selectedDepartment = '';
  String _selectedCounter = '';
  String _selectedVehicleCategory = 'Market';
  String _selectedProductType = 'Surface-FTL';

  late final TextEditingController _freightController;
  final FocusNode _freightFocusNode = FocusNode();
  final GlobalKey _freightKey = GlobalKey();
  final GlobalKey _productTypeKey = GlobalKey();
  String _lastCustomerText = '';
  String? _autoFilledConsignorGst;

  List<String> _customerOptions = [];
  List<String> _departmentOptions = [];
  List<String> _counterOptions = [];

  final List<String> _vehicleCategoryOptions = [
    'Market',
    'Dedicated',
    'Own',
    'Attached',
  ];

  final List<String> _productTypeOptions = [
    'Surface-FTL',
    'Surface-PTL',
    'Global-TT',
    'Global-MT',
    'AIR',
  ];

  @override
  void initState() {
    super.initState();
    final rec = widget.item.record;
    final master = MasterDataService.instance;

    _customerOptions = List<String>.from(master.getCustomers());
    _counterOptions = List<String>.from(master.getCounters());

    // 1. Customer: Pre-populate from OCR or leave empty (respect explicit edits & Unicharm rule)
    final directCust = (rec['Customer Name *'] ?? rec['Customer Name'] ?? rec['Customer'] ?? rec['customer'] ?? rec['customer_name'] ?? '').trim();
    final cust = rec.containsKey('Customer Name *')
        ? directCust
        : (directCust.isNotEmpty ? directCust : (rec['cngr *'] ?? rec['cngr'] ?? '').trim());
    _customerController = TextEditingController(text: cust);

    final isCustomEdited = rec['_custom_edited'] == 'true';

    // 2. Department: Populate ONLY the departments mapped to the selected customer from ManiFest.xlsx
    _departmentOptions = List<String>.from(master.getDepartmentDropdownOptions(cust));
    final dept = rec['Depatment Name'] ?? rec['department'] ?? '';
    final resolvedCustKey = master.resolveManifestCustomerKey(cust);
    if (dept.isNotEmpty && _departmentOptions.contains(dept)) {
      _selectedDepartment = dept;
    } else if (isCustomEdited && dept.isNotEmpty && (resolvedCustKey == null || !master.getAllDepartments().contains(dept))) {
      _selectedDepartment = dept;
    } else {
      _selectedDepartment = '';
    }

    // 3. Counter: Exact preservation from BookingCounterMast.xlsx without fallback or fake insertion
    final counter = rec['Counter'] ?? rec['Counter name'] ?? rec['counter'] ?? '';
    if (isCustomEdited) {
      _selectedCounter = counter;
    } else if (counter.isNotEmpty && _counterOptions.contains(counter)) {
      _selectedCounter = counter;
    } else {
      _selectedCounter = '';
    }

    // 4. Vehicle Category: Separate from Vehicle Type *, default to Market (matching Web)
    final rawVehCat = (rec['Vehicle Category'] ?? rec['VehicleCategory'] ?? rec['Vehicle Category *'] ?? '').trim();
    final matchedVehCat = _vehicleCategoryOptions.firstWhere(
      (opt) => opt.toLowerCase() == rawVehCat.toLowerCase(),
      orElse: () => 'Market',
    );
    _selectedVehicleCategory = matchedVehCat;

    // 5. Freight: Mandatory manual entry. Keep empty by default; do not display 0 or automatic values.
    final rawFrt = (rec['freight  *'] ?? rec['freight'] ?? '').trim();
    final frt = (rawFrt == '0' || rawFrt == '0.00' || rawFrt == '0.0') ? '' : rawFrt;
    _freightController = TextEditingController(text: frt);

    // 6. Product Type: Keep separate from Product Code, default to Surface-FTL for new records
    final hasExplicitProdType = rec.containsKey('product_type') || rec.containsKey('Product Type');
    final pType = (rec['product_type'] ?? rec['Product Type'] ?? '').trim();
    if (isCustomEdited && hasExplicitProdType) {
      _selectedProductType = pType;
    } else if (_productTypeOptions.contains(pType)) {
      _selectedProductType = pType;
    } else {
      _selectedProductType = 'Surface-FTL';
    }

    // 7. Driver Details: Populated only from OCR extraction / manual entry (driver_master auto-fill disabled matching Web)
    String dName = (rec['Driver Name *'] ?? rec['driver_name'] ?? rec['owner_or_driver_name'] ?? '').trim();
    String dMob = (rec['Mobile no   *'] ?? rec['mobile_no'] ?? rec['driver_mobile'] ?? rec['mobile'] ?? '').trim();
    String dLic = (rec['Liscense No *'] ?? rec['license_no'] ?? rec['driving_licence_number'] ?? '').trim();
    String dVal = (rec['Valid Up to *'] ?? rec['Valid Up to'] ?? rec['valid_up_to'] ?? rec['dl_valid_till'] ?? '').trim();
    if (dMob == '9999999999' || dMob == '0000000000') dMob = '';

    _driverNameController = TextEditingController(text: dName);
    _driverMobileController = TextEditingController(text: dMob);
    _licenseNoController = TextEditingController(text: dLic);
    _licenseValidController = TextEditingController(text: dVal);

    _departmentController = TextEditingController(text: _selectedDepartment);
    _counterController = TextEditingController(text: _selectedCounter);
    _productTypeController = TextEditingController(text: _selectedProductType);

    _lastCustomerText = cust;

    _customerController.addListener(_onCustomerChanged);
    _customerController.addListener(_onFieldChanged);
    _departmentController.addListener(_onDepartmentTextChanged);
    _counterController.addListener(_onCounterTextChanged);
    _productTypeController.addListener(_onProductTypeTextChanged);
    _freightController.addListener(_onFreightChanged);
    _driverNameController.addListener(_onFieldChanged);
    _driverMobileController.addListener(_onFieldChanged);
    _licenseNoController.addListener(_onFieldChanged);
    _licenseValidController.addListener(_onFieldChanged);
  }

  void _onFieldChanged() {
    if (_hasValidated && mounted) {
      setState(() {});
    }
  }

  void _onDepartmentTextChanged() {
    final nextVal = _departmentController.text;
    if (_selectedDepartment != nextVal || _invalidDepartment) {
      setState(() {
        _selectedDepartment = nextVal;
        _invalidDepartment = false;
      });
    }
  }

  void _onCounterTextChanged() {
    final nextVal = _counterController.text;
    if (_selectedCounter != nextVal || _invalidCounter) {
      setState(() {
        _selectedCounter = nextVal;
        _invalidCounter = false;
      });
    }
  }

  void _onProductTypeTextChanged() {
    final nextVal = _productTypeController.text.trim();
    if (_selectedProductType != nextVal || _invalidProductType) {
      setState(() {
        _selectedProductType = nextVal;
        _invalidProductType = false;
      });
    }
  }

  void _onFreightChanged() {
    if (mounted) {
      setState(() {});
    }
  }

  void _onCustomerChanged() {
    final newCust = _customerController.text.trim();
    final newDepts = MasterDataService.instance.getDepartmentDropdownOptions(newCust);
    bool shouldClearDepartment = false;
    if (newCust != _lastCustomerText) {
      _lastCustomerText = newCust;
      if (newCust.isNotEmpty) {
        _autoFilledConsignorGst = MasterDataService.instance.matchPartyGst(newCust);
      } else {
        _autoFilledConsignorGst = null;
      }
      if (_selectedDepartment.isNotEmpty && !newDepts.contains(_selectedDepartment)) {
        shouldClearDepartment = true;
      }
    }
    if (shouldClearDepartment) {
      _selectedDepartment = '';
      if (_departmentController.text.isNotEmpty) {
        _departmentController.text = '';
      }
    }
    setState(() {
      _departmentOptions = newDepts;
      if (shouldClearDepartment) {
        _invalidDepartment = false;
      }
    });
  }

  @override
  void dispose() {
    _customerController.removeListener(_onCustomerChanged);
    _customerController.removeListener(_onFieldChanged);
    _customerController.dispose();
    _departmentController.removeListener(_onDepartmentTextChanged);
    _departmentController.dispose();
    _counterController.removeListener(_onCounterTextChanged);
    _counterController.dispose();
    _productTypeController.removeListener(_onProductTypeTextChanged);
    _productTypeController.dispose();
    _freightController.removeListener(_onFreightChanged);
    _driverNameController.removeListener(_onFieldChanged);
    _driverNameController.dispose();
    _driverMobileController.removeListener(_onFieldChanged);
    _driverMobileController.dispose();
    _licenseNoController.removeListener(_onFieldChanged);
    _licenseNoController.dispose();
    _licenseValidController.removeListener(_onFieldChanged);
    _licenseValidController.dispose();
    _customerFocusNode.dispose();
    _departmentFocusNode.dispose();
    _counterFocusNode.dispose();
    _productTypeFocusNode.dispose();
    _driverNameFocusNode.dispose();
    _driverMobileFocusNode.dispose();
    _licenseNoFocusNode.dispose();
    _licenseValidFocusNode.dispose();
    _freightController.dispose();
    _freightFocusNode.dispose();
    super.dispose();
  }

  void _showMandatoryIncompleteModal(List<Map<String, String>> emptyMandatory) {
    final count = emptyMandatory.length;
    showDialog<void>(
      context: context,
      barrierDismissible: false,
      builder: (ctx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        titlePadding: const EdgeInsets.fromLTRB(20, 20, 20, 10),
        contentPadding: const EdgeInsets.symmetric(horizontal: 20, vertical: 10),
        actionsPadding: const EdgeInsets.fromLTRB(16, 12, 16, 16),
        title: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: const [
                Icon(Icons.warning_amber_rounded, color: Color(0xFFDC2626), size: 24),
                SizedBox(width: 8),
                Expanded(
                  child: Text(
                    'Mandatory Fields Incomplete',
                    style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold, color: Color(0xFF0F172A)),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 4),
            const Text(
              'Required Details Missing Across Pages',
              style: TextStyle(fontSize: 12, color: Color(0xFF64748B), fontWeight: FontWeight.w500),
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
                'Total: $count missing or invalid mandatory field${count == 1 ? '' : 's'}:',
                style: const TextStyle(fontSize: 13, fontWeight: FontWeight.bold, color: Color(0xFF334155)),
              ),
              const SizedBox(height: 10),
              Flexible(
                child: ListView.builder(
                  shrinkWrap: true,
                  itemCount: count,
                  itemBuilder: (context, idx) {
                    final item = emptyMandatory[idx];
                    final tabStr = item['tabLabel'] != null ? ' (${item['tabLabel']})' : '';
                    return InkWell(
                      onTap: () {
                        Navigator.of(ctx).pop();
                        _navigateToMissingField(item);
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
                              child: Text(
                                '${item['label']}$tabStr',
                                style: const TextStyle(fontSize: 12, fontWeight: FontWeight.bold, color: Color(0xFF0F172A)),
                              ),
                            ),
                            const Icon(Icons.arrow_forward_ios, size: 12, color: Color(0xFF94A3B8)),
                          ],
                        ),
                      ),
                    );
                  },
                ),
              ),
              const SizedBox(height: 12),
              const Text(
                'Tap any field above or choose an action below to complete mandatory details.',
                style: TextStyle(fontSize: 12, color: Color(0xFF475569)),
              ),
            ],
          ),
        ),
        actions: [
          Row(
            children: [
              Expanded(
                child: OutlinedButton.icon(
                  onPressed: () {
                    Navigator.of(ctx).pop();
                    final firstStep2 = emptyMandatory.firstWhere(
                      (m) => m['screen'] == 'step2',
                      orElse: () => {},
                    );
                    if (firstStep2.isNotEmpty) {
                      _navigateToMissingField(firstStep2);
                    } else {
                      _saveCurrentStateAndReturn();
                    }
                  },
                  icon: const Icon(Icons.arrow_back, size: 15),
                  label: const Text(
                    'Back to LR Data',
                    style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold),
                    maxLines: 1,
                  ),
                  style: OutlinedButton.styleFrom(
                    foregroundColor: const Color(0xFF0284C7),
                    side: const BorderSide(color: Color(0xFFBAE6FD)),
                    padding: const EdgeInsets.symmetric(vertical: 12, horizontal: 4),
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: FilledButton(
                  key: const Key('modal_fix_first_field_btn'),
                  onPressed: () {
                    Navigator.of(ctx).pop();
                    _navigateToMissingField(emptyMandatory.first);
                  },
                  style: FilledButton.styleFrom(
                    backgroundColor: const Color(0xFF0284C7),
                    padding: const EdgeInsets.symmetric(vertical: 12, horizontal: 4),
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
                  ),
                  child: const Text(
                    'Fix Incomplete Field',
                    style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold),
                    maxLines: 1,
                  ),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  BatchItem _collectUpdatedItem() {
    final updated = Map<String, String>.from(widget.item.record);
    final custVal = _customerController.text.trim();
    updated['Customer Name *'] = custVal;
    updated['Customer Name'] = custVal;
    updated['Customer'] = custVal;
    updated['customer'] = custVal;
    updated['customer_name'] = custVal;
    final existingGst = (updated['cngrgstno *'] ?? updated['cngrgstno'] ?? '').trim();
    if (_autoFilledConsignorGst != null &&
        _autoFilledConsignorGst!.trim().isNotEmpty &&
        (existingGst.isEmpty || existingGst == _appliedAutoConsignorGst)) {
      final gst = _autoFilledConsignorGst!.trim();
      _appliedAutoConsignorGst = gst;
      updated['cngrgstno *'] = gst;
      updated['cngrgstno'] = gst;
      updated['Consignor GSTIN'] = gst;
      updated['consignor_gstin'] = gst;
      updated['cngr_gstno'] = gst;
    }
    updated['_custom_edited'] = 'true';
    updated['Depatment Name'] = _selectedDepartment;
    updated['department'] = _selectedDepartment;
    updated['Counter'] = _selectedCounter;
    updated['Counter name'] = _selectedCounter;
    updated['counter'] = _selectedCounter;
    final resolvedBranch = MasterDataService.instance.getBranchNameForCounter(_selectedCounter);
    updated['Branch'] = resolvedBranch;
    updated['branchrefcode'] = resolvedBranch;
    updated['Vehicle Category'] = _selectedVehicleCategory;
    updated['VehicleCategory'] = _selectedVehicleCategory;
    updated['Vehicle Category *'] = _selectedVehicleCategory;
    updated['freight  *'] = _freightController.text.trim();
    updated['freight'] = _freightController.text.trim();
    updated['product_type'] = _selectedProductType;
    updated['Product Type'] = _selectedProductType;
    updated['Driver Name *'] = _driverNameController.text.trim();
    updated['driver_name'] = _driverNameController.text.trim();
    updated['Mobile no   *'] = _driverMobileController.text.trim();
    updated['mobile_no'] = _driverMobileController.text.trim();
    updated['Liscense No *'] = _licenseNoController.text.trim();
    updated['license_no'] = _licenseNoController.text.trim();
    updated['Valid Up to *'] = _licenseValidController.text.trim();
    updated['valid_up_to'] = _licenseValidController.text.trim();
    updated['dl_valid_till'] = _licenseValidController.text.trim();
    return widget.item.copyWith(record: updated);
  }

  void _saveCurrentStateAndReturn({Map<String, String>? targetMissing}) {
    if (_isReturning) return;
    _isReturning = true;
    final savedItem = _collectUpdatedItem();
    widget.controller.updateItem(savedItem);

    if (targetMissing != null && targetMissing.isNotEmpty) {
      final tabIndex = int.tryParse(targetMissing['tabIndex'] ?? '0') ?? 0;
      Navigator.of(context).pop({
        'backToLrData': true,
        'targetKey': targetMissing['key'],
        'tabIndex': tabIndex,
        'label': targetMissing['label'],
        'updatedItem': savedItem,
      });
    } else {
      Navigator.of(context).pop({
        'backToLrData': true,
        'tabIndex': 3,
        'updatedItem': savedItem,
      });
    }
  }

  void _navigateToMissingField(Map<String, String> item) {
    if (item['screen'] == 'step2') {
      _saveCurrentStateAndReturn(targetMissing: item);
    } else {
      _scrollToAndFocusCustomField(item['key'] ?? '');
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text('Please complete mandatory field: ${item['label']}'),
            backgroundColor: const Color(0xFFDC2626),
            duration: const Duration(seconds: 3),
            behavior: SnackBarBehavior.floating,
          ),
        );
      }
    }
  }

  void _scrollToAndFocusCustomField(String key) {
    GlobalKey? targetKey;
    FocusNode? targetFocus;
    if (key == 'freight  *' || key == 'freight') {
      targetKey = _freightKey;
      targetFocus = _freightFocusNode;
    } else if (key == 'Customer Name *') {
      targetKey = _customerKey;
      targetFocus = _customerFocusNode;
    } else if (key == 'Depatment Name' || key == 'department') {
      targetFocus = _departmentFocusNode;
    } else if (key == 'Counter') {
      targetKey = _counterKey;
      targetFocus = _counterFocusNode;
    } else if (key == 'Vehicle Category') {
      targetKey = _categoryKey;
    } else if (key == 'Product Type') {
      targetKey = _productTypeKey;
      targetFocus = _productTypeFocusNode;
    } else if (key == 'Driver Name *') {
      targetKey = _driverNameKey;
      targetFocus = _driverNameFocusNode;
    } else if (key == 'Mobile no   *') {
      targetKey = _driverMobileKey;
      targetFocus = _driverMobileFocusNode;
    } else if (key == 'Liscense No *') {
      targetKey = _licenseNoKey;
      targetFocus = _licenseNoFocusNode;
    } else if (key == 'Valid Up to *') {
      targetKey = _licenseValidKey;
      targetFocus = _licenseValidFocusNode;
    }

    if (targetKey?.currentContext != null) {
      Scrollable.ensureVisible(
        targetKey!.currentContext!,
        duration: const Duration(milliseconds: 350),
        curve: Curves.easeInOut,
        alignment: 0.2,
      );
    }
    targetFocus?.requestFocus();
  }

  void _saveAndVerify() {
    // Always preserve all currently entered fields as a draft in controller before validation
    final candidate = _collectUpdatedItem();
    final updated = candidate.record;
    widget.controller.updateItem(candidate);

    final master = MasterDataService.instance;
    final cust = _customerController.text.trim();
    if (_selectedDepartment.isNotEmpty && !master.isDepartmentValid(_selectedDepartment, cust)) {
      setState(() {
        _hasValidated = true;
        _invalidDepartment = true;
      });
      _scrollToAndFocusCustomField('Depatment Name');
      final resolvedCust = master.resolveManifestCustomerKey(cust);
      final errMsg = resolvedCust != null
          ? 'Validation Error: Department "$_selectedDepartment" is not valid for customer "$resolvedCust" in ManiFest.xlsx.'
          : 'Validation Error: Department "$_selectedDepartment" is not recognized in ManiFest.xlsx.';
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(errMsg),
          backgroundColor: Colors.red,
        ),
      );
      return;
    }
    if (_selectedCounter.isNotEmpty && !master.isCounterValid(_selectedCounter)) {
      setState(() {
        _hasValidated = true;
        _invalidCounter = true;
      });
      _scrollToAndFocusCustomField('Counter');
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('Validation Error: Counter "$_selectedCounter" is not recognized in BookingCounterMast.xlsx.'),
          backgroundColor: Colors.red,
        ),
      );
      return;
    }
    if (_selectedProductType.isNotEmpty && !_productTypeOptions.contains(_selectedProductType)) {
      setState(() {
        _hasValidated = true;
        _invalidProductType = true;
      });
      _scrollToAndFocusCustomField('Product Type');
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('Validation Error: Product Type "$_selectedProductType" must be selected from allowed master options.'),
          backgroundColor: Colors.red,
        ),
      );
      return;
    }

    // Duplicate LR number check (excluding the currently edited item)
    final grnoField = candidate.resolveField('grno (*)').trim();
    final candidateLr = grnoField.isNotEmpty
        ? grnoField
        : BatchProcessingController.extractLrNoFromRecord(updated).trim();
    if (candidateLr.isNotEmpty &&
        widget.controller.isDuplicate(
          lrNo: candidateLr,
          excludeItemId: widget.item.id,
        )) {
      showDialog<void>(
        context: context,
        builder: (ctx) => AlertDialog(
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
          title: const Row(
            children: [
              Icon(Icons.warning_amber_rounded, color: Colors.amber, size: 28),
              SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Duplicate LR',
                  style: TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
                ),
              ),
            ],
          ),
          content: Text(
            'LR Number "$candidateLr" already exists in your batch or previous uploads. Duplicate LR numbers are not allowed.',
            style: const TextStyle(fontSize: 13, height: 1.4),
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

    // Collect all missing mandatory fields matching Web
    final emptyMandatory = <Map<String, String>>[];

    void checkStep2(String key, String label, String tabLabel, int tabIndex) {
      if (candidate.isMandatoryFieldMissingOrInvalid(key)) {
        emptyMandatory.add({
          'key': key,
          'label': label,
          'tabLabel': tabLabel,
          'tabIndex': tabIndex.toString(),
          'screen': 'step2',
        });
      }
    }

    checkStep2('grno (*)', 'LR / Consignment No. *', 'Basic Details', 0);
    checkStep2('grdt *', 'LR Date *', 'Basic Details', 0);
    checkStep2('Vehicle No *', 'Vehicle No. *', 'Basic Details', 0);
    checkStep2('Vehicle Type *', 'Vehicle Type *', 'Basic Details', 0);
    checkStep2('cngr *', 'Consignor Name *', 'Consignor / Consignee', 1);
    checkStep2('cngrgstno *', 'Consignor GSTIN *', 'Consignor / Consignee', 1);
    checkStep2('cnge *', 'Consignee Name *', 'Consignor / Consignee', 1);
    checkStep2('ShipmentNo', 'Shipment No *', 'Consignor / Consignee', 1);
    checkStep2('goods', 'Description of Goods *', 'Cargo Details', 2);
    checkStep2('Loading Start date *', 'Loading Date *', 'Cargo Details', 2);
    checkStep2('LoadingTime', 'Loading Time *', 'Cargo Details', 2);

    void checkCustom(String val, String key, String label) {
      if (val.trim().isEmpty || val == '-' || val.toLowerCase() == 'null' || val.toLowerCase() == 'none') {
        emptyMandatory.add({
          'key': key,
          'label': label,
          'tabLabel': 'Master Data',
          'tabIndex': '4',
          'screen': 'custom',
        });
      }
    }

    checkCustom(_customerController.text, 'Customer Name *', 'Customer Name *');
    checkCustom(_selectedCounter, 'Counter', 'Counter *');
    checkCustom(_selectedVehicleCategory, 'Vehicle Category', 'Vehicle Category *');
    checkCustom(_freightController.text, 'freight  *', 'Freight Charge *');
    checkCustom(_selectedProductType, 'Product Type', 'Product Type *');
    checkCustom(_driverNameController.text, 'Driver Name *', 'Driver Name *');
    checkCustom(_driverMobileController.text, 'Mobile no   *', 'Driver Mobile No *');
    checkCustom(_licenseNoController.text, 'Liscense No *', 'Driver License No *');
    checkCustom(_licenseValidController.text, 'Valid Up to *', 'Driver License Valid Up to *');

    if (emptyMandatory.isNotEmpty) {
      setState(() => _hasValidated = true);

      final firstMissing = emptyMandatory.first;
      if (firstMissing['screen'] == 'custom') {
        _scrollToAndFocusCustomField(firstMissing['key'] ?? '');
      }

      _showMandatoryIncompleteModal(emptyMandatory);
      return;
    }

    // Mark record as verified and clear any pending, cancelled, or stale export flags
    _isReturning = true;
    updated['is_verified'] = 'true';
    updated.remove('pending_verification');
    updated.remove('is_cancelled');
    updated['is_exported'] = 'false';
    updated.remove('exported_at');

    final newItem = widget.item.copyWith(
      record: updated,
      status: BatchItemStatus.completed,
      editedAt: DateTime.now(),
      clearExportedAt: true,
    );
    widget.controller.updateItem(newItem);

    final nextPending = MultiLrSwitcherBar.nextPendingFor(widget.controller, newItem);
    if (nextPending != null) {
      Navigator.of(context).pushAndRemoveUntil(
        MaterialPageRoute(
          builder: (_) => EditBiltyScreen(
            item: nextPending,
            controller: widget.controller,
          ),
        ),
        (route) => route.isFirst,
      );
      return;
    }

    // Web Parity: Navigate directly to Step 3: LR List (BatchQueueScreen)
    Navigator.of(context).pushAndRemoveUntil(
      MaterialPageRoute(
        builder: (_) => BatchQueueScreen(
          controller: widget.controller,
        ),
      ),
      (route) => route.isFirst,
    );
  }

  @override
  Widget build(BuildContext context) {
    const brandNavy = Color(0xFF0F172A);
    const brandBlue = Color(0xFF0284C7);

    return PopScope(
      canPop: false,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop) {
          _saveCurrentStateAndReturn();
        }
      },
      child: Scaffold(
      backgroundColor: const Color(0xFFF8FAFC),
      appBar: AppBar(
        backgroundColor: Colors.white,
        elevation: 0.5,
        leading: IconButton(
          icon: const Icon(Icons.arrow_back, color: brandNavy),
          onPressed: () => _saveCurrentStateAndReturn(),
        ),
        title: const Text(
          'LR Customization & Driver Details',
          style: TextStyle(color: brandNavy, fontSize: 16, fontWeight: FontWeight.bold),
        ),
        centerTitle: false,
        actions: const [],
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(40),
          child: Container(
            color: Colors.white,
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 4),
            child: Row(
              children: [
                OutlinedButton.icon(
                  style: OutlinedButton.styleFrom(
                    foregroundColor: brandNavy,
                    backgroundColor: const Color(0xFFF1F5F9),
                    side: const BorderSide(color: Color(0xFFCBD5E1)),
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                    minimumSize: const Size(0, 30),
                  ),
                  icon: const Icon(Icons.arrow_back, size: 14),
                  label: const Text('Back to LR Data', style: TextStyle(fontSize: 11, fontWeight: FontWeight.bold)),
                  onPressed: () => _saveCurrentStateAndReturn(),
                ),
                const SizedBox(width: 8),
                OutlinedButton.icon(
                  style: OutlinedButton.styleFrom(
                    foregroundColor: brandBlue,
                    backgroundColor: const Color(0xFFF0F9FF),
                    side: const BorderSide(color: Color(0xFFBAE6FD)),
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(8)),
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                    minimumSize: const Size(0, 30),
                  ),
                  icon: const Icon(Icons.image_outlined, size: 14),
                  label: const Text('View LR Image', style: TextStyle(fontSize: 11, fontWeight: FontWeight.bold)),
                  onPressed: () {
                    final idx = widget.controller.items.indexWhere((i) => i.id == widget.item.id);
                    BillingImageViewer.show(
                      context,
                      items: widget.controller.items.isNotEmpty ? widget.controller.items : [widget.item],
                      initialIndex: idx >= 0 ? idx : 0,
                      controller: widget.controller,
                    );
                  },
                ),
              ],
            ),
          ),
        ),
      ),
      body: SafeArea(
        child: Column(
          children: [
            Expanded(
              child: SingleChildScrollView(
                padding: const EdgeInsets.all(16),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    // Section 1: Customer & Department
                    _buildSectionCard(
                      title: 'Customer & Department',
                      icon: Icons.business_outlined,
                      children: [
                        _buildLabel('Customer *', showError: _hasValidated && _customerController.text.trim().isEmpty),
                        KeyedSubtree(
                          key: _customerKey,
                          child: Builder(
                            builder: (context) {
                              final isCustErr = _hasValidated && _customerController.text.trim().isEmpty;
                              return InlineSearchableDropdownField(
                                fieldKey: const Key('custom_customer_field'),
                                toggleButtonKey: const Key('picker_btn_custom_customer'),
                                controller: _customerController,
                                focusNode: _customerFocusNode,
                                optionsProvider: () => _customerOptions,
                                style: const TextStyle(
                                  fontSize: 14,
                                  fontWeight: FontWeight.w500,
                                  color: Color(0xFF0F172A),
                                  fontStyle: FontStyle.normal,
                                ),
                                decoration: _buildDropdownInputDecoration(
                                  hintText: 'Select or enter customer from ManiFest',
                                  showError: isCustErr,
                                  prefixIcon: Icon(
                                    Icons.search,
                                    size: 20,
                                    color: isCustErr ? const Color(0xFFEF4444) : Colors.blueGrey,
                                  ),
                                ),
                              );
                            },
                          ),
                        ),
                        const SizedBox(height: 14),
                        _buildLabel('Department', showError: _hasValidated && _invalidDepartment),
                        KeyedSubtree(
                          key: const Key('selector_custom_department'),
                          child: InlineSearchableDropdownField(
                            fieldKey: const Key('custom_department_field'),
                            toggleButtonKey: const Key('picker_btn_custom_department'),
                            controller: _departmentController,
                            focusNode: _departmentFocusNode,
                            optionsProvider: () => _departmentOptions,
                            style: const TextStyle(
                              fontSize: 13,
                              fontWeight: FontWeight.w500,
                              color: Color(0xFF0F172A),
                              fontStyle: FontStyle.normal,
                            ),
                            decoration: _buildDropdownInputDecoration(
                              hintText: 'Search or Select Department from ManiFest',
                              showError: _hasValidated && _invalidDepartment,
                            ),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 16),

                    // Section 2: Counter & Vehicle Category
                    _buildSectionCard(
                      title: 'Counter & Vehicle Category',
                      icon: Icons.local_shipping_outlined,
                      children: [
                        _buildLabel('Counter *', showError: _hasValidated && (_selectedCounter.trim().isEmpty || _invalidCounter)),
                        KeyedSubtree(
                          key: _counterKey,
                          child: KeyedSubtree(
                            key: const Key('selector_custom_counter'),
                            child: InlineSearchableDropdownField(
                              fieldKey: const Key('custom_counter_field'),
                              toggleButtonKey: const Key('picker_btn_custom_counter'),
                              controller: _counterController,
                              focusNode: _counterFocusNode,
                              optionsProvider: () => _counterOptions,
                              style: const TextStyle(
                                fontSize: 13,
                                fontWeight: FontWeight.w500,
                                color: Color(0xFF0F172A),
                                fontStyle: FontStyle.normal,
                              ),
                              decoration: _buildDropdownInputDecoration(
                                hintText: 'Search or Select Counter from Master',
                                showError: _hasValidated && (_selectedCounter.trim().isEmpty || _invalidCounter),
                              ),
                            ),
                          ),
                        ),
                        const SizedBox(height: 14),
                        Row(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  _buildLabel('Vehicle Category *', showError: _hasValidated && _selectedVehicleCategory.trim().isEmpty),
                                  KeyedSubtree(
                                    key: _categoryKey,
                                    child: Builder(
                                      builder: (context) {
                                        final isCatErr = _hasValidated && _selectedVehicleCategory.trim().isEmpty;
                                        return DropdownButtonFormField<String>(
                                          isExpanded: true,
                                          initialValue: _vehicleCategoryOptions.contains(_selectedVehicleCategory) ? _selectedVehicleCategory : null,
                                          items: _vehicleCategoryOptions
                                              .map((v) => DropdownMenuItem(value: v, child: Text(v, style: const TextStyle(fontSize: 13))))
                                              .toList(),
                                          onChanged: (val) {
                                            if (val != null) setState(() => _selectedVehicleCategory = val);
                                          },
                                          decoration: InputDecoration(
                                            filled: true,
                                            fillColor: isCatErr ? const Color(0xFFFEF2F2) : Colors.white,
                                            border: OutlineInputBorder(
                                              borderRadius: BorderRadius.circular(10),
                                              borderSide: BorderSide(
                                                color: isCatErr ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
                                                width: isCatErr ? 1.2 : 1.0,
                                              ),
                                            ),
                                            enabledBorder: OutlineInputBorder(
                                              borderRadius: BorderRadius.circular(10),
                                              borderSide: BorderSide(
                                                color: isCatErr ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
                                                width: isCatErr ? 1.2 : 1.0,
                                              ),
                                            ),
                                            focusedBorder: OutlineInputBorder(
                                              borderRadius: BorderRadius.circular(10),
                                              borderSide: const BorderSide(
                                                color: Color(0xFF0284C7),
                                                width: 1.5,
                                              ),
                                            ),
                                            contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
                                          ),
                                        );
                                      },
                                    ),
                                  ),
                                ],
                              ),
                            ),
                            const SizedBox(width: 12),
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  _buildLabel(
                                    'Freight *',
                                    showError: _freightController.text.trim().isEmpty,
                                  ),
                                  KeyedSubtree(
                                    key: _freightKey,
                                    child: Builder(
                                      builder: (context) {
                                        final isFrtErr = _freightController.text.trim().isEmpty;
                                        return TextField(
                                          key: const Key('custom_freight_field'),
                                          controller: _freightController,
                                          focusNode: _freightFocusNode,
                                          keyboardType: const TextInputType.numberWithOptions(decimal: true),
                                          style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: Color(0xFF1E293B)),
                                          decoration: InputDecoration(
                                            hintText: '0.00',
                                            filled: true,
                                            fillColor: isFrtErr ? const Color(0xFFFEF2F2) : Colors.white,
                                            border: OutlineInputBorder(
                                              borderRadius: BorderRadius.circular(10),
                                              borderSide: BorderSide(
                                                color: isFrtErr ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
                                                width: isFrtErr ? 1.2 : 1.0,
                                              ),
                                            ),
                                            enabledBorder: OutlineInputBorder(
                                              borderRadius: BorderRadius.circular(10),
                                              borderSide: BorderSide(
                                                color: isFrtErr ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
                                                width: isFrtErr ? 1.2 : 1.0,
                                              ),
                                            ),
                                            focusedBorder: OutlineInputBorder(
                                              borderRadius: BorderRadius.circular(10),
                                              borderSide: BorderSide(
                                                color: isFrtErr ? const Color(0xFFDC2626) : const Color(0xFF0284C7),
                                                width: 1.5,
                                              ),
                                            ),
                                            contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
                                          ),
                                        );
                                      },
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 14),
                        _buildLabel('Product Type *', showError: _hasValidated && (_selectedProductType.trim().isEmpty || _invalidProductType)),
                        KeyedSubtree(
                          key: _productTypeKey,
                          child: KeyedSubtree(
                            key: const Key('selector_custom_product_type'),
                            child: InlineSearchableDropdownField(
                              fieldKey: const Key('custom_product_type_field'),
                              toggleButtonKey: const Key('picker_btn_custom_product_type'),
                              controller: _productTypeController,
                              focusNode: _productTypeFocusNode,
                              optionsProvider: () => _productTypeOptions,
                              style: const TextStyle(
                                fontSize: 13,
                                fontWeight: FontWeight.w500,
                                color: Color(0xFF0F172A),
                                fontStyle: FontStyle.normal,
                              ),
                              decoration: _buildDropdownInputDecoration(
                                hintText: 'Search or Select Product Type',
                                showError: _hasValidated && (_selectedProductType.trim().isEmpty || _invalidProductType),
                              ),
                            ),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 16),

                    // Section 3: Driver Information (Manual / OCR Input)
                    _buildSectionCard(
                      title: 'Driver Information',
                      icon: Icons.person_pin_outlined,
                      children: [
                        _buildLabel('Driver Name *', showError: _hasValidated && _driverNameController.text.trim().isEmpty),
                        KeyedSubtree(
                          key: _driverNameKey,
                          child: Builder(
                            builder: (context) {
                              final isDrvErr = _hasValidated && _driverNameController.text.trim().isEmpty;
                              return TextField(
                                controller: _driverNameController,
                                focusNode: _driverNameFocusNode,
                                style: const TextStyle(
                                  fontSize: 14,
                                  fontWeight: FontWeight.w500,
                                  color: Color(0xFF0F172A),
                                  fontStyle: FontStyle.normal,
                                ),
                                decoration: InputDecoration(
                                  hintText: 'Driver Full Name',
                                  hintStyle: const TextStyle(
                                    color: Color(0xFF94A3B8),
                                    fontSize: 13,
                                    fontStyle: FontStyle.italic,
                                    fontWeight: FontWeight.normal,
                                  ),
                                  filled: true,
                                  fillColor: isDrvErr ? const Color(0xFFFEF2F2) : Colors.white,
                                  border: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(10),
                                    borderSide: BorderSide(
                                      color: isDrvErr ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
                                      width: isDrvErr ? 1.2 : 1.0,
                                    ),
                                  ),
                                  enabledBorder: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(10),
                                    borderSide: BorderSide(
                                      color: isDrvErr ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
                                      width: isDrvErr ? 1.2 : 1.0,
                                    ),
                                  ),
                                  focusedBorder: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(10),
                                    borderSide: BorderSide(
                                      color: isDrvErr ? const Color(0xFFDC2626) : const Color(0xFF0284C7),
                                      width: 1.5,
                                    ),
                                  ),
                                  contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
                                ),
                              );
                            },
                          ),
                        ),
                        const SizedBox(height: 14),
                        _buildLabel('Mobile No. *', showError: _hasValidated && _driverMobileController.text.trim().isEmpty),
                        KeyedSubtree(
                          key: _driverMobileKey,
                          child: Builder(
                            builder: (context) {
                              final isMobErr = _hasValidated && _driverMobileController.text.trim().isEmpty;
                              return TextField(
                                controller: _driverMobileController,
                                focusNode: _driverMobileFocusNode,
                                keyboardType: TextInputType.phone,
                                maxLength: 10,
                                style: const TextStyle(
                                  fontSize: 14,
                                  fontWeight: FontWeight.w500,
                                  color: Color(0xFF0F172A),
                                  fontStyle: FontStyle.normal,
                                ),
                                decoration: InputDecoration(
                                  prefixText: '+91 ',
                                  counterText: '',
                                  hintText: '10-digit mobile number',
                                  hintStyle: const TextStyle(
                                    color: Color(0xFF94A3B8),
                                    fontSize: 13,
                                    fontStyle: FontStyle.italic,
                                    fontWeight: FontWeight.normal,
                                  ),
                                  filled: true,
                                  fillColor: isMobErr ? const Color(0xFFFEF2F2) : Colors.white,
                                  border: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(10),
                                    borderSide: BorderSide(
                                      color: isMobErr ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
                                      width: isMobErr ? 1.2 : 1.0,
                                    ),
                                  ),
                                  enabledBorder: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(10),
                                    borderSide: BorderSide(
                                      color: isMobErr ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
                                      width: isMobErr ? 1.2 : 1.0,
                                    ),
                                  ),
                                  focusedBorder: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(10),
                                    borderSide: BorderSide(
                                      color: isMobErr ? const Color(0xFFDC2626) : const Color(0xFF0284C7),
                                      width: 1.5,
                                    ),
                                  ),
                                  contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
                                ),
                              );
                            },
                          ),
                        ),
                        const SizedBox(height: 14),
                        _buildLabel('License No. *', showError: _hasValidated && _licenseNoController.text.trim().isEmpty),
                        KeyedSubtree(
                          key: _licenseNoKey,
                          child: Builder(
                            builder: (context) {
                              final isLicErr = _hasValidated && _licenseNoController.text.trim().isEmpty;
                              return TextField(
                                controller: _licenseNoController,
                                focusNode: _licenseNoFocusNode,
                                style: const TextStyle(
                                  fontSize: 14,
                                  fontWeight: FontWeight.w500,
                                  color: Color(0xFF0F172A),
                                  fontStyle: FontStyle.normal,
                                ),
                                decoration: InputDecoration(
                                  hintText: 'e.g. KA23 20000044025',
                                  hintStyle: const TextStyle(
                                    color: Color(0xFF94A3B8),
                                    fontSize: 13,
                                    fontStyle: FontStyle.italic,
                                    fontWeight: FontWeight.normal,
                                  ),
                                  filled: true,
                                  fillColor: isLicErr ? const Color(0xFFFEF2F2) : Colors.white,
                                  border: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(10),
                                    borderSide: BorderSide(
                                      color: isLicErr ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
                                      width: isLicErr ? 1.2 : 1.0,
                                    ),
                                  ),
                                  enabledBorder: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(10),
                                    borderSide: BorderSide(
                                      color: isLicErr ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
                                      width: isLicErr ? 1.2 : 1.0,
                                    ),
                                  ),
                                  focusedBorder: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(10),
                                    borderSide: BorderSide(
                                      color: isLicErr ? const Color(0xFFDC2626) : const Color(0xFF0284C7),
                                      width: 1.5,
                                    ),
                                  ),
                                  contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
                                ),
                              );
                            },
                          ),
                        ),
                        const SizedBox(height: 14),
                        _buildLabel('License Valid Up To *', showError: _hasValidated && _licenseValidController.text.trim().isEmpty),
                        KeyedSubtree(
                          key: _licenseValidKey,
                          child: Builder(
                            builder: (context) {
                              final isValErr = _hasValidated && _licenseValidController.text.trim().isEmpty;
                              return TextField(
                                controller: _licenseValidController,
                                focusNode: _licenseValidFocusNode,
                                style: const TextStyle(
                                  fontSize: 14,
                                  fontWeight: FontWeight.w500,
                                  color: Color(0xFF0F172A),
                                  fontStyle: FontStyle.normal,
                                ),
                                decoration: InputDecoration(
                                  hintText: 'Valid Up To',
                                  hintStyle: const TextStyle(
                                    color: Color(0xFF94A3B8),
                                    fontSize: 13,
                                    fontStyle: FontStyle.italic,
                                    fontWeight: FontWeight.normal,
                                  ),
                                  suffixIcon: IconButton(
                                    key: const Key('custom_license_valid_picker_btn'),
                                    icon: const Icon(Icons.calendar_today, size: 18, color: Colors.blueGrey),
                                    tooltip: 'Select date',
                                    onPressed: () => pickDateForController(
                                      context,
                                      _licenseValidController,
                                      onDatePicked: _onFieldChanged,
                                    ),
                                  ),
                                  filled: true,
                                  fillColor: isValErr ? const Color(0xFFFEF2F2) : Colors.white,
                                  border: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(10),
                                    borderSide: BorderSide(
                                      color: isValErr ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
                                      width: isValErr ? 1.2 : 1.0,
                                    ),
                                  ),
                                  enabledBorder: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(10),
                                    borderSide: BorderSide(
                                      color: isValErr ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
                                      width: isValErr ? 1.2 : 1.0,
                                    ),
                                  ),
                                  focusedBorder: OutlineInputBorder(
                                    borderRadius: BorderRadius.circular(10),
                                    borderSide: BorderSide(
                                      color: isValErr ? const Color(0xFFDC2626) : const Color(0xFF0284C7),
                                      width: 1.5,
                                    ),
                                  ),
                                  contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
                                ),
                              );
                            },
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 24),

                    // Bottom Action Buttons: Cancel, Back to LR Data, & Save & Verify
                    Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Row(
                          children: [
                            Expanded(
                              flex: 1,
                              child: OutlinedButton(
                                onPressed: () async {
                                  final shouldCancel = await showCancelVerificationConfirmation(context);
                                  if (shouldCancel && context.mounted) {
                                    _isReturning = true;
                                    Navigator.of(context).pop({'cancelled': true});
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
                              flex: 1,
                              child: ElevatedButton.icon(
                                onPressed: _saveAndVerify,
                                icon: const Icon(Icons.check_circle_outline, size: 18),
                                label: const Text(
                                  'Save & Verify',
                                  style: TextStyle(fontWeight: FontWeight.bold, fontSize: 13),
                                  maxLines: 1,
                                  overflow: TextOverflow.visible,
                                ),
                                style: ElevatedButton.styleFrom(
                                  backgroundColor: brandBlue,
                                  foregroundColor: Colors.white,
                                  padding: const EdgeInsets.symmetric(vertical: 14, horizontal: 8),
                                  shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
                                ),
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 8),
                        TextButton.icon(
                          onPressed: () => _saveCurrentStateAndReturn(),
                          icon: const Icon(Icons.arrow_back, size: 14, color: brandNavy),
                          label: const Text(
                            'Back to LR Data',
                            style: TextStyle(fontWeight: FontWeight.bold, fontSize: 12, color: brandNavy),
                          ),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
            ),

            // Step Indicator Flow Bar (Step 6)
            StepIndicatorBar(
              currentStep: 2,
              controller: widget.controller,
            ),
          ],
        ),
      ),
      ),
    );
  }

  InputDecoration _buildDropdownInputDecoration({
    required String hintText,
    bool showError = false,
    Widget? prefixIcon,
  }) {
    return InputDecoration(
      hintText: hintText,
      hintStyle: const TextStyle(
        color: Color(0xFF94A3B8),
        fontSize: 13,
        fontStyle: FontStyle.italic,
        fontWeight: FontWeight.normal,
      ),
      prefixIcon: prefixIcon,
      filled: true,
      fillColor: showError ? const Color(0xFFFEF2F2) : Colors.white,
      border: OutlineInputBorder(
        borderRadius: BorderRadius.circular(10),
        borderSide: BorderSide(
          color: showError ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
          width: showError ? 1.2 : 1.0,
        ),
      ),
      enabledBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(10),
        borderSide: BorderSide(
          color: showError ? const Color(0xFFEF4444) : const Color(0xFFCBD5E1),
          width: showError ? 1.2 : 1.0,
        ),
      ),
      focusedBorder: OutlineInputBorder(
        borderRadius: BorderRadius.circular(10),
        borderSide: BorderSide(
          color: showError ? const Color(0xFFDC2626) : const Color(0xFF0284C7),
          width: 1.5,
        ),
      ),
      contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
    );
  }

  Widget _buildLabel(String text, {bool showError = false}) {
    final isMandatory = text.contains('*');
    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Text(
        text,
        style: TextStyle(
          fontSize: 12,
          fontWeight: FontWeight.w600,
          color: showError
              ? const Color(0xFFDC2626)
              : (isMandatory ? const Color(0xFF0F172A) : const Color(0xFF64748B)),
        ),
      ),
    );
  }

  Widget _buildSectionCard({
    required String title,
    required IconData icon,
    required List<Widget> children,
    Widget? action,
  }) {
    return Card(
      elevation: 0,
      color: Colors.white,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(16),
        side: const BorderSide(color: Color(0xFFE2E8F0)),
      ),
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Icon(icon, size: 18, color: const Color(0xFF0284C7)),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    title,
                    style: const TextStyle(
                      fontSize: 15,
                      fontWeight: FontWeight.bold,
                      color: Color(0xFF0F172A),
                    ),
                  ),
                ),
                ?action,
              ],
            ),
            const Divider(height: 20, color: Color(0xFFF1F5F9)),
            ...children,
          ],
        ),
      ),
    );
  }
}
