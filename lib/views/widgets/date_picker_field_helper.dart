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

/// Opens a compact anchored 24-hour custom time picker (Hour 00..23,
/// Minute 00..59, Selected Time preview) near [anchorContext] without covering
/// the entire screen. Writes `HH:MM` only when Save is tapped.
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

  final parsed = BatchItem.parseStrictTime24h(controller.text);
  final String? initialHour = parsed?.hour.toString().padLeft(2, '0');
  final String? initialMinute = parsed?.minute.toString().padLeft(2, '0');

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

  const _CompactLoadingTimePickerDialog({
    required this.anchorRect,
    required this.initialHour,
    required this.initialMinute,
  });

  @override
  State<_CompactLoadingTimePickerDialog> createState() =>
      _CompactLoadingTimePickerDialogState();
}

class _CompactLoadingTimePickerDialogState
    extends State<_CompactLoadingTimePickerDialog> {
  static final List<String> _hours =
      List.generate(24, (i) => i.toString().padLeft(2, '0'));
  static final List<String> _minutes =
      List.generate(60, (i) => i.toString().padLeft(2, '0'));

  String? _selectedHour;
  String? _selectedMinute;

  @override
  void initState() {
    super.initState();
    _selectedHour = widget.initialHour;
    _selectedMinute = widget.initialMinute;
  }

  bool get _canConfirm => _selectedHour != null && _selectedMinute != null;

  String get _previewText => '${_selectedHour ?? '--'}:${_selectedMinute ?? '--'}';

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
          height: 34,
          padding: const EdgeInsets.symmetric(horizontal: 8),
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
    const estPopupH = 216.0;

    final safeTop = mq.padding.top + margin;
    final viewBottom = screenH - mq.viewInsets.bottom - mq.padding.bottom - margin;
    final double safeBottom = viewBottom > safeTop + 60.0 ? viewBottom : screenH - margin;
    final availW = (screenW - margin * 2).clamp(200.0, screenW);
    final popupW = availW < 280.0 ? availW : 280.0;
    final maxAllowedH = (safeBottom - safeTop).clamp(96.0, 280.0);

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
    final boxMaxH = (safeBottom - top).clamp(96.0, maxAllowedH);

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
              constraints: BoxConstraints(maxHeight: boxMaxH),
              decoration: BoxDecoration(
                color: Colors.white,
                borderRadius: BorderRadius.circular(14),
                border: Border.all(color: const Color(0xFFCBD5E1)),
              ),
              child: SingleChildScrollView(
                padding: const EdgeInsets.fromLTRB(12, 8, 12, 8),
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
                          'HH:MM',
                          style: TextStyle(
                            fontSize: 10,
                            fontWeight: FontWeight.w600,
                            color: Color(0xFF64748B),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 6),
                    Row(
                      children: [
                        Expanded(
                          child: _buildSelector(
                            dropdownKey: const Key('loading_time_hour_dropdown'),
                            label: 'Hour (00–23)',
                            hint: 'Hr',
                            value: _selectedHour,
                            items: _hours,
                            onChanged: (v) => setState(() => _selectedHour = v),
                          ),
                        ),
                        const SizedBox(width: 8),
                        Expanded(
                          child: _buildSelector(
                            dropdownKey: const Key('loading_time_minute_dropdown'),
                            label: 'Minute (00–59)',
                            hint: 'Min',
                            value: _selectedMinute,
                            items: _minutes,
                            onChanged: (v) => setState(() => _selectedMinute = v),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 6),
                    Container(
                      key: const Key('loading_time_preview_box'),
                      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
                      decoration: BoxDecoration(
                        color: const Color(0xFFF0F9FF),
                        borderRadius: BorderRadius.circular(8),
                        border: Border.all(color: const Color(0xFFBAE6FD)),
                      ),
                      child: Row(
                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                        children: [
                          const Text(
                            'Selected Time',
                            style: TextStyle(
                              fontSize: 11,
                              fontWeight: FontWeight.w600,
                              color: Color(0xFF475569),
                            ),
                          ),
                          Text(
                            _previewText,
                            key: const Key('loading_time_preview'),
                            style: const TextStyle(
                              fontSize: 13,
                              fontWeight: FontWeight.bold,
                              fontFeatures: [FontFeature.tabularFigures()],
                              color: Color(0xFF0369A1),
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 6),
                    const Divider(height: 1, color: Color(0xFFF1F5F9)),
                    const SizedBox(height: 4),
                    Row(
                      mainAxisAlignment: MainAxisAlignment.end,
                      children: [
                        TextButton(
                          key: const Key('loading_time_cancel_btn'),
                          style: TextButton.styleFrom(
                            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
                            minimumSize: const Size(0, 30),
                            tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                          ),
                          onPressed: () => Navigator.of(context).pop(),
                          child: const Text(
                            'Cancel',
                            style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
                          ),
                        ),
                        const SizedBox(width: 6),
                        FilledButton(
                          key: const Key('loading_time_save_btn'),
                          style: FilledButton.styleFrom(
                            backgroundColor: const Color(0xFF0284C7),
                            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 4),
                            minimumSize: const Size(0, 30),
                            tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                          ),
                          onPressed: _canConfirm
                              ? () => Navigator.of(context).pop(
                                    '$_selectedHour:$_selectedMinute',
                                  )
                              : null,
                          child: const Text(
                            'Save',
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
