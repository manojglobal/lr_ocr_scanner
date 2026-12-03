import 'package:flutter/material.dart';
import '../../models/batch_item.dart';

/// Opens a material date picker initialized from [controller.text] (DD-MM-YYYY /
/// DD/MM/YYYY / YYYY-MM-DD) and writes the selected date back in `DD-MM-YYYY`
/// format.
Future<void> pickDateForController(
  BuildContext context,
  TextEditingController controller, {
  VoidCallback? onDatePicked,
}) async {
  final now = DateTime.now();
  final firstDate = DateTime(2000);
  final lastDate = DateTime(2100);
  DateTime? parsed;

  final raw = controller.text.trim();
  if (raw.isNotEmpty) {
    final isoMatch = RegExp(r'^(\d{4})[\/\-\.](\d{1,2})[\/\-\.](\d{1,2})$').firstMatch(raw);
    if (isoMatch != null) {
      final y = int.tryParse(isoMatch.group(1)!);
      final m = int.tryParse(isoMatch.group(2)!);
      final d = int.tryParse(isoMatch.group(3)!);
      if (y != null && m != null && d != null && m >= 1 && m <= 12 && d >= 1 && d <= 31) {
        parsed = DateTime(y, m, d);
      }
    } else {
      final dmyMatch = RegExp(r'^(\d{1,2})[\/\-\.](\d{1,2})[\/\-\.](\d{2,4})$').firstMatch(raw);
      if (dmyMatch != null) {
        final d = int.tryParse(dmyMatch.group(1)!);
        final m = int.tryParse(dmyMatch.group(2)!);
        final yRaw = int.tryParse(dmyMatch.group(3)!);
        if (d != null && m != null && yRaw != null && m >= 1 && m <= 12 && d >= 1 && d <= 31) {
          final fullY = yRaw < 100 ? 2000 + yRaw : yRaw;
          parsed = DateTime(fullY, m, d);
        }
      }
    }
  }

  DateTime initial = parsed ?? now;
  if (initial.isBefore(firstDate)) initial = firstDate;
  if (initial.isAfter(lastDate)) initial = lastDate;

  final picked = await showDatePicker(
    context: context,
    initialDate: initial,
    firstDate: firstDate,
    lastDate: lastDate,
  );
  if (picked == null) return;

  final dd = picked.day.toString().padLeft(2, '0');
  final mm = picked.month.toString().padLeft(2, '0');
  final yyyy = picked.year.toString().padLeft(4, '0');
  final formatted = '$dd-$mm-$yyyy';

  controller.value = TextEditingValue(
    text: formatted,
    selection: TextSelection.collapsed(offset: formatted.length),
  );
  onDatePicked?.call();
}

/// Opens a compact anchored 3-dropdown custom time picker (Hour 01..12,
/// Minute 00..59, AM/PM) near [anchorContext] without covering the entire screen.
/// Writes the confirmed selection as `HH:MM AM/PM` only when Done is tapped.
Future<void> pickTimeForController(
  BuildContext context,
  TextEditingController controller, {
  VoidCallback? onTimePicked,
  BuildContext? anchorContext,
  Rect? anchorRect,
}) async {
  Rect? resolvedAnchor = anchorRect;
  if (resolvedAnchor == null) {
    final targetCtx = anchorContext ?? context;
    final renderObj = targetCtx.findRenderObject();
    if (renderObj is RenderBox && renderObj.attached && renderObj.hasSize) {
      resolvedAnchor = renderObj.localToGlobal(Offset.zero) & renderObj.size;
    }
  }

  final parsed = BatchItem.parseStrictTime12h(controller.text);
  final String? initialHour = parsed?.hour12.toString().padLeft(2, '0');
  final String? initialMinute = parsed?.minute.toString().padLeft(2, '0');
  final String? initialPeriod = parsed?.period;

  final picked = await showGeneralDialog<String>(
    context: context,
    barrierDismissible: true,
    barrierLabel: 'Dismiss loading time picker',
    barrierColor: Colors.black.withAlpha(18),
    transitionDuration: const Duration(milliseconds: 140),
    pageBuilder: (dialogCtx, _, _) {
      return _CompactLoadingTimePickerDialog(
        anchorRect: resolvedAnchor,
        initialHour: initialHour,
        initialMinute: initialMinute,
        initialPeriod: initialPeriod,
      );
    },
  );

  if (picked == null || picked.isEmpty) return;

  controller.value = TextEditingValue(
    text: picked,
    selection: TextSelection.collapsed(offset: picked.length),
  );
  onTimePicked?.call();
}

class _CompactLoadingTimePickerDialog extends StatefulWidget {
  final Rect? anchorRect;
  final String? initialHour;
  final String? initialMinute;
  final String? initialPeriod;

  const _CompactLoadingTimePickerDialog({
    required this.anchorRect,
    required this.initialHour,
    required this.initialMinute,
    required this.initialPeriod,
  });

  @override
  State<_CompactLoadingTimePickerDialog> createState() =>
      _CompactLoadingTimePickerDialogState();
}

class _CompactLoadingTimePickerDialogState
    extends State<_CompactLoadingTimePickerDialog> {
  static final List<String> _hours =
      List.generate(12, (i) => (i + 1).toString().padLeft(2, '0'));
  static final List<String> _minutes =
      List.generate(60, (i) => i.toString().padLeft(2, '0'));
  static const List<String> _periods = ['AM', 'PM'];

  String? _selectedHour;
  String? _selectedMinute;
  String? _selectedPeriod;

  @override
  void initState() {
    super.initState();
    _selectedHour = widget.initialHour;
    _selectedMinute = widget.initialMinute;
    _selectedPeriod = widget.initialPeriod;
  }

  bool get _canConfirm =>
      _selectedHour != null && _selectedMinute != null && _selectedPeriod != null;

  Widget _buildSelector({
    required Key dropdownKey,
    required String label,
    required String hint,
    required String? value,
    required List<String> items,
    required ValueChanged<String?> onChanged,
  }) {
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          label,
          style: const TextStyle(
            fontSize: 10,
            fontWeight: FontWeight.w600,
            color: Color(0xFF64748B),
          ),
        ),
        const SizedBox(height: 3),
        Container(
          height: 38,
          padding: const EdgeInsets.symmetric(horizontal: 6),
          decoration: BoxDecoration(
            color: const Color(0xFFF8FAFC),
            borderRadius: BorderRadius.circular(8),
            border: Border.all(color: const Color(0xFFCBD5E1)),
          ),
          child: DropdownButtonHideUnderline(
            child: DropdownButton<String>(
              key: dropdownKey,
              isExpanded: true,
              isDense: true,
              menuMaxHeight: 240,
              value: value,
              hint: Text(
                hint,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(fontSize: 12, color: Color(0xFF94A3B8)),
              ),
              style: const TextStyle(
                fontSize: 12.5,
                fontWeight: FontWeight.w600,
                color: Color(0xFF0F172A),
              ),
              icon: const Icon(Icons.keyboard_arrow_down, size: 16, color: Color(0xFF475569)),
              items: items
                  .map(
                    (v) => DropdownMenuItem<String>(
                      value: v,
                      child: Text(v, overflow: TextOverflow.ellipsis),
                    ),
                  )
                  .toList(),
              onChanged: onChanged,
            ),
          ),
        ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final mq = MediaQuery.of(context);
    final screenW = mq.size.width;
    final screenH = mq.size.height;
    const margin = 8.0;
    const gap = 6.0;
    const estPopupH = 160.0;

    final safeTop = mq.padding.top + margin;
    final viewBottom = screenH - mq.viewInsets.bottom - mq.padding.bottom - margin;
    final double safeBottom = viewBottom > safeTop + 60.0 ? viewBottom : screenH - margin;
    final availW = (screenW - margin * 2).clamp(200.0, screenW);
    final popupW = availW < 300.0 ? availW : 300.0;
    final maxAllowedH = (safeBottom - safeTop).clamp(96.0, 260.0);

    final anchor = widget.anchorRect;
    double left;
    if (anchor != null) {
      left = anchor.right - popupW;
      if (left < margin) left = anchor.left;
      final maxLeft = (screenW - popupW - margin).clamp(margin, screenW);
      left = left.clamp(margin, maxLeft);
    } else {
      left = ((screenW - popupW) / 2).clamp(margin, screenW);
    }

    double top;
    if (anchor != null) {
      final spaceBelow = safeBottom - anchor.bottom - gap;
      final spaceAbove = anchor.top - safeTop - gap;
      if (spaceBelow >= estPopupH) {
        top = anchor.bottom + gap;
      } else if (spaceAbove >= estPopupH || spaceAbove > spaceBelow) {
        top = anchor.top - estPopupH - gap;
      } else {
        top = safeBottom - estPopupH;
      }
    } else {
      top = safeTop + ((safeBottom - safeTop - estPopupH) / 2);
    }
    final effectiveH = maxAllowedH < estPopupH ? maxAllowedH : estPopupH;
    final maxTop = (safeBottom - effectiveH).clamp(safeTop, screenH);
    top = top.clamp(safeTop, maxTop);

    return Stack(
      children: [
        Positioned.fill(
          child: GestureDetector(
            behavior: HitTestBehavior.translucent,
            onTap: () => Navigator.of(context).pop(),
          ),
        ),
        Positioned(
          left: left,
          top: top,
          width: popupW,
          child: Material(
            color: Colors.white,
            elevation: 10,
            shadowColor: Colors.black.withAlpha(45),
            borderRadius: BorderRadius.circular(14),
            clipBehavior: Clip.antiAlias,
            child: Container(
              key: const Key('loading_time_picker_popup'),
              constraints: BoxConstraints(maxHeight: maxAllowedH),
              decoration: BoxDecoration(
                color: Colors.white,
                borderRadius: BorderRadius.circular(14),
                border: Border.all(color: const Color(0xFFCBD5E1)),
              ),
              child: SingleChildScrollView(
                padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    const Row(
                      children: [
                        Icon(Icons.access_time, size: 15, color: Color(0xFF0284C7)),
                        SizedBox(width: 6),
                        Expanded(
                          child: Text(
                            'Select Loading Time',
                            style: TextStyle(
                              fontSize: 12,
                              fontWeight: FontWeight.bold,
                              color: Color(0xFF0F172A),
                            ),
                            overflow: TextOverflow.ellipsis,
                          ),
                        ),
                        Text(
                          'HH:MM AM/PM',
                          style: TextStyle(fontSize: 10, color: Color(0xFF64748B)),
                        ),
                      ],
                    ),
                    const SizedBox(height: 8),
                    Row(
                      children: [
                        Expanded(
                          flex: 3,
                          child: _buildSelector(
                            dropdownKey: const Key('loading_time_hour_dropdown'),
                            label: 'Hour',
                            hint: 'Hr',
                            value: _selectedHour,
                            items: _hours,
                            onChanged: (v) => setState(() => _selectedHour = v),
                          ),
                        ),
                        const SizedBox(width: 6),
                        Expanded(
                          flex: 3,
                          child: _buildSelector(
                            dropdownKey: const Key('loading_time_minute_dropdown'),
                            label: 'Minute',
                            hint: 'Min',
                            value: _selectedMinute,
                            items: _minutes,
                            onChanged: (v) => setState(() => _selectedMinute = v),
                          ),
                        ),
                        const SizedBox(width: 6),
                        Expanded(
                          flex: 4,
                          child: _buildSelector(
                            dropdownKey: const Key('loading_time_period_dropdown'),
                            label: 'AM/PM',
                            hint: 'AM/PM',
                            value: _selectedPeriod,
                            items: _periods,
                            onChanged: (v) => setState(() => _selectedPeriod = v),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 10),
                    Row(
                      mainAxisAlignment: MainAxisAlignment.end,
                      children: [
                        TextButton(
                          key: const Key('loading_time_cancel_btn'),
                          style: TextButton.styleFrom(
                            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
                            minimumSize: const Size(0, 34),
                          ),
                          onPressed: () => Navigator.of(context).pop(),
                          child: const Text(
                            'Cancel',
                            style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
                          ),
                        ),
                        const SizedBox(width: 6),
                        FilledButton(
                          key: const Key('loading_time_done_btn'),
                          style: FilledButton.styleFrom(
                            backgroundColor: const Color(0xFF0284C7),
                            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6),
                            minimumSize: const Size(0, 34),
                          ),
                          onPressed: _canConfirm
                              ? () => Navigator.of(context).pop(
                                    '$_selectedHour:$_selectedMinute $_selectedPeriod',
                                  )
                              : null,
                          child: const Text(
                            'Done',
                            style: TextStyle(fontSize: 12, fontWeight: FontWeight.bold),
                          ),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ],
    );
  }
}
