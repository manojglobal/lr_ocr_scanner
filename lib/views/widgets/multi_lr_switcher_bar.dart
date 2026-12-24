import 'package:flutter/material.dart';
import '../../models/batch_item.dart';
import '../../state/batch_controller.dart';

/// Isolated top LR Switcher Bar for Multiple LRs detected in a Single PDF.
/// Renders [SizedBox.shrink] for normal single-LR items.
class MultiLrSwitcherBar extends StatelessWidget {
  final BatchItem currentItem;
  final BatchProcessingController controller;
  final ValueChanged<BatchItem> onSelectItem;

  const MultiLrSwitcherBar({
    super.key,
    required this.currentItem,
    required this.controller,
    required this.onSelectItem,
  });

  /// Returns all items belonging to the same multi-LR PDF batch, sorted by group index.
  static List<BatchItem> siblingsFor(BatchProcessingController controller, BatchItem item) {
    final batchId = (item.record['multi_lr_batch_id'] ?? '').trim();
    if (batchId.isEmpty) return const [];
    final siblings = controller.items
        .where((i) => (i.record['multi_lr_batch_id'] ?? '').trim() == batchId)
        .toList();
    if (siblings.length < 2) return const [];
    siblings.sort((a, b) {
      final ai = int.tryParse(a.record['group_index'] ?? '') ?? 0;
      final bi = int.tryParse(b.record['group_index'] ?? '') ?? 0;
      return ai.compareTo(bi);
    });
    return siblings;
  }

  /// Returns the next unverified sibling LR in the same batch, if any.
  static BatchItem? nextPendingFor(BatchProcessingController controller, BatchItem item) {
    final siblings = siblingsFor(controller, item);
    for (final s in siblings) {
      if (s.id != item.id && !s.isVerified) return s;
    }
    return null;
  }

  static String _labelFor(BatchItem item, int fallbackIdx) {
    final rec = item.record;
    for (final key in const ['LR No *', 'grno (*)', 'grno', 'lrno', 'BNF LR No']) {
      final v = (rec[key] ?? '').trim();
      if (v.isNotEmpty && v != '0' && v.toLowerCase() != 'null') return v;
    }
    return 'LR ${fallbackIdx + 1}';
  }

  @override
  Widget build(BuildContext context) {
    final siblings = siblingsFor(controller, currentItem);
    if (siblings.length < 2) return const SizedBox.shrink();

    final sourceName = (currentItem.record['source_filename'] ?? '').trim().isNotEmpty
        ? currentItem.record['source_filename']!.trim()
        : currentItem.fileName;
    final totalPages = int.tryParse(currentItem.record['source_total_pages'] ?? '') ??
        siblings.fold<int>(0, (sum, s) => sum + (int.tryParse(s.record['page_count'] ?? '') ?? 1));
    final totalLrs = siblings.length;
    final verifiedCount = siblings.where((s) => s.isVerified).length;
    final progress = totalLrs > 0 ? (verifiedCount / totalLrs).clamp(0.0, 1.0) : 0.0;

    return Container(
      margin: const EdgeInsets.fromLTRB(12, 8, 12, 4),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: const Color(0xFFE2E8F0)),
        boxShadow: const [
          BoxShadow(color: Color(0x0A0F172A), blurRadius: 4, offset: Offset(0, 1)),
        ],
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          Row(
            children: [
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 2),
                decoration: BoxDecoration(
                  color: const Color(0xFFEF4444),
                  borderRadius: BorderRadius.circular(5),
                ),
                child: const Text(
                  'PDF',
                  style: TextStyle(fontSize: 8, fontWeight: FontWeight.w800, color: Colors.white),
                ),
              ),
              const SizedBox(width: 6),
              Expanded(
                child: Text(
                  '$sourceName  |  $totalPages pages  |  $totalLrs LRs detected',
                  style: const TextStyle(fontSize: 11.5, fontWeight: FontWeight.w700, color: Color(0xFF0F172A)),
                  overflow: TextOverflow.ellipsis,
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          Row(
            children: [
              Text(
                '$verifiedCount of $totalLrs verified',
                style: const TextStyle(fontSize: 11, fontWeight: FontWeight.w700, color: Color(0xFF334155)),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(99),
                  child: LinearProgressIndicator(
                    value: progress,
                    minHeight: 6,
                    backgroundColor: const Color(0xFFE2E8F0),
                    valueColor: const AlwaysStoppedAnimation<Color>(Color(0xFF10B981)),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: Row(
              children: [
                for (var i = 0; i < siblings.length; i++) ...[
                  if (i > 0) const SizedBox(width: 8),
                  _buildPill(siblings[i], i),
                ],
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildPill(BatchItem s, int idx) {
    final isActive = s.id == currentItem.id;
    final isVerified = s.isVerified;
    final label = _labelFor(s, idx);

    final Color bg;
    final Color fg;
    final Color border;
    final IconData? icon;
    final String statusText;

    if (isActive) {
      bg = const Color(0xFF2563EB);
      fg = Colors.white;
      border = const Color(0xFF2563EB);
      icon = isVerified ? Icons.check_circle_outline : null;
      statusText = isVerified ? 'Verified' : 'In review';
    } else if (isVerified) {
      bg = const Color(0xFFECFDF5);
      fg = const Color(0xFF047857);
      border = const Color(0xFFA7F3D0);
      icon = Icons.check_circle_outline;
      statusText = 'Verified';
    } else {
      bg = const Color(0xFFF8FAFC);
      fg = const Color(0xFF475569);
      border = const Color(0xFFE2E8F0);
      icon = Icons.schedule;
      statusText = 'Pending';
    }

    return Material(
      color: bg,
      borderRadius: BorderRadius.circular(8),
      child: InkWell(
        borderRadius: BorderRadius.circular(8),
        onTap: isActive ? null : () => onSelectItem(s),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(8),
            border: Border.all(color: border),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (icon != null) ...[
                Icon(icon, size: 14, color: fg),
                const SizedBox(width: 5),
              ],
              Text(
                '$label · $statusText',
                style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700, color: fg),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
