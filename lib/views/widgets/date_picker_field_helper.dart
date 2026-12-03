import 'package:flutter/material.dart';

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

/// Opens a material time picker initialized from [controller.text] (HH:MM or
/// H:MM AM/PM) and writes the selected time back in 24-hour `HH:MM` format.
Future<void> pickTimeForController(
  BuildContext context,
  TextEditingController controller, {
  VoidCallback? onTimePicked,
}) async {
  TimeOfDay initial = TimeOfDay.now();
  final raw = controller.text.trim();
  if (raw.isNotEmpty) {
    final m12 = RegExp(r'^(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])$').firstMatch(raw);
    if (m12 != null) {
      var h = int.tryParse(m12.group(1)!) ?? 0;
      final min = int.tryParse(m12.group(2)!) ?? 0;
      final ap = m12.group(4)!.toLowerCase();
      if (h >= 1 && h <= 12 && min >= 0 && min <= 59) {
        if (ap == 'pm' && h != 12) h += 12;
        if (ap == 'am' && h == 12) h = 0;
        initial = TimeOfDay(hour: h, minute: min);
      }
    } else {
      final m24 = RegExp(r'^(\d{1,2}):(\d{2})(?::(\d{2}))?$').firstMatch(raw);
      if (m24 != null) {
        final h = int.tryParse(m24.group(1)!) ?? -1;
        final min = int.tryParse(m24.group(2)!) ?? -1;
        if (h >= 0 && h <= 23 && min >= 0 && min <= 59) {
          initial = TimeOfDay(hour: h, minute: min);
        }
      }
    }
  }

  final picked = await showTimePicker(
    context: context,
    initialTime: initial,
  );
  if (picked == null) return;

  final hh = picked.hour.toString().padLeft(2, '0');
  final mm = picked.minute.toString().padLeft(2, '0');
  final formatted = '$hh:$mm';

  controller.value = TextEditingValue(
    text: formatted,
    selection: TextSelection.collapsed(offset: formatted.length),
  );
  onTimePicked?.call();
}
