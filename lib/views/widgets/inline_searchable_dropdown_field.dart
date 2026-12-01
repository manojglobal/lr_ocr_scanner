import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

/// A directly typeable text field with an inline, live-filtering dropdown overlay.
///
/// Users can type directly into the field and immediately see matching options
/// without tapping a separate search button. An optional chevron button toggles
/// the same inline list for browse convenience.
class InlineSearchableDropdownField extends StatefulWidget {
  final Key? fieldKey;
  final Key? toggleButtonKey;
  final TextEditingController controller;
  final FocusNode? focusNode;
  final List<String> Function() optionsProvider;
  final InputDecoration decoration;
  final TextStyle? style;
  final List<TextInputFormatter>? inputFormatters;
  final TextCapitalization textCapitalization;
  final ValueChanged<String>? onChanged;
  final ValueChanged<String>? onOptionSelected;
  final String emptyOptionsMessage;
  final int maxResults;
  final bool showToggleButton;
  final bool clearFilterOnExactMatchFocus;

  const InlineSearchableDropdownField({
    super.key,
    this.fieldKey,
    this.toggleButtonKey,
    required this.controller,
    this.focusNode,
    required this.optionsProvider,
    required this.decoration,
    this.style,
    this.inputFormatters,
    this.textCapitalization = TextCapitalization.none,
    this.onChanged,
    this.onOptionSelected,
    this.emptyOptionsMessage = 'No matching entries found',
    this.maxResults = 100,
    this.showToggleButton = true,
    this.clearFilterOnExactMatchFocus = true,
  });

  @override
  State<InlineSearchableDropdownField> createState() =>
      _InlineSearchableDropdownFieldState();
}

class _InlineSearchableDropdownFieldState
    extends State<InlineSearchableDropdownField> {
  final LayerLink _layerLink = LayerLink();
  final Object _tapRegionGroupId = Object();

  late FocusNode _effectiveFocusNode;
  bool _ownsFocusNode = false;

  OverlayEntry? _overlayEntry;
  bool _isOpen = false;
  bool _browseAllMode = false;
  bool _isHandlingSelection = false;
  String _lastText = '';

  @override
  void initState() {
    super.initState();
    _initFocusNode(widget.focusNode);
    _lastText = widget.controller.text;
    widget.controller.addListener(_onControllerChanged);
  }

  void _initFocusNode(FocusNode? externalNode) {
    if (externalNode != null) {
      _effectiveFocusNode = externalNode;
      _ownsFocusNode = false;
    } else {
      _effectiveFocusNode = FocusNode();
      _ownsFocusNode = true;
    }
    _effectiveFocusNode.addListener(_onFocusChanged);
  }

  @override
  void didUpdateWidget(covariant InlineSearchableDropdownField oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.controller != widget.controller) {
      oldWidget.controller.removeListener(_onControllerChanged);
      _lastText = widget.controller.text;
      widget.controller.addListener(_onControllerChanged);
    }
    if (oldWidget.focusNode != widget.focusNode) {
      _effectiveFocusNode.removeListener(_onFocusChanged);
      if (_ownsFocusNode) {
        _effectiveFocusNode.dispose();
      }
      _initFocusNode(widget.focusNode);
    }
    if (_isOpen) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted && _isOpen) {
          _overlayEntry?.markNeedsBuild();
        }
      });
    }
  }

  @override
  void deactivate() {
    _removeOverlay();
    super.deactivate();
  }

  @override
  void dispose() {
    _removeOverlay();
    widget.controller.removeListener(_onControllerChanged);
    _effectiveFocusNode.removeListener(_onFocusChanged);
    if (_ownsFocusNode) {
      _effectiveFocusNode.dispose();
    }
    super.dispose();
  }

  void _onFocusChanged() {
    if (!mounted) return;
    if (_effectiveFocusNode.hasFocus) {
      if (!_isHandlingSelection) {
        _openDropdown(checkExactMatch: true);
      }
    } else {
      _closeDropdown();
    }
  }

  void _onControllerChanged() {
    final currentText = widget.controller.text;
    if (currentText == _lastText) return;
    _lastText = currentText;

    if (!_isHandlingSelection && _effectiveFocusNode.hasFocus) {
      _browseAllMode = false;
      if (!_isOpen) {
        _openDropdown(checkExactMatch: false);
      } else {
        _overlayEntry?.markNeedsBuild();
      }
    }
  }

  void _openDropdown({required bool checkExactMatch}) {
    if (!mounted) return;
    final options = widget.optionsProvider();
    final trimmed = widget.controller.text.trim();
    if (checkExactMatch) {
      final isExact = widget.clearFilterOnExactMatchFocus &&
          (trimmed.isEmpty ||
              options.any((opt) => opt.trim().toLowerCase() == trimmed.toLowerCase()));
      _browseAllMode = isExact;
    } else {
      _browseAllMode = trimmed.isEmpty;
    }

    if (_overlayEntry == null) {
      final overlay = Overlay.maybeOf(context);
      if (overlay == null) return;
      _overlayEntry = OverlayEntry(builder: _buildOverlay);
      overlay.insert(_overlayEntry!);
    } else {
      _overlayEntry!.markNeedsBuild();
    }
    if (!_isOpen) {
      setState(() => _isOpen = true);
    }
  }

  void _closeDropdown() {
    final wasOpen = _isOpen;
    _removeOverlay();
    if (wasOpen && mounted) {
      setState(() => _isOpen = false);
    }
  }

  void _removeOverlay() {
    _overlayEntry?.remove();
    _overlayEntry = null;
    _isOpen = false;
  }

  void _toggleFromButton() {
    if (_isOpen) {
      _closeDropdown();
      return;
    }
    if (!_effectiveFocusNode.hasFocus) {
      _effectiveFocusNode.requestFocus();
    }
    _browseAllMode = true;
    _openDropdown(checkExactMatch: false);
  }

  List<String> _computeFilteredOptions() {
    final allOptions = widget.optionsProvider();
    if (allOptions.isEmpty) return const [];

    final q = _browseAllMode ? '' : widget.controller.text.trim().toLowerCase();
    if (q.isEmpty) {
      return allOptions.take(widget.maxResults).toList();
    }

    final prefixMatches = <String>[];
    final substringMatches = <String>[];
    for (final opt in allOptions) {
      final lower = opt.toLowerCase();
      if (lower.startsWith(q)) {
        prefixMatches.add(opt);
      } else if (lower.contains(q)) {
        substringMatches.add(opt);
      }
    }
    return [...prefixMatches, ...substringMatches].take(widget.maxResults).toList();
  }

  void _selectOption(String option) {
    _isHandlingSelection = true;
    _lastText = option;
    widget.controller.value = TextEditingValue(
      text: option,
      selection: TextSelection.collapsed(offset: option.length),
    );
    widget.onChanged?.call(option);
    widget.onOptionSelected?.call(option);
    _closeDropdown();
    _isHandlingSelection = false;
  }

  Widget _buildOverlay(BuildContext overlayContext) {
    final targetRender = context.findRenderObject();
    if (targetRender is! RenderBox || !targetRender.attached || !targetRender.hasSize) {
      return const SizedBox.shrink();
    }

    final size = targetRender.size;
    final topLeft = targetRender.localToGlobal(Offset.zero);
    final mq = MediaQuery.of(overlayContext);
    final screenHeight = mq.size.height;
    final viewBottom = screenHeight - mq.viewInsets.bottom - mq.padding.bottom;
    final viewTop = mq.padding.top + 8.0;

    final spaceBelow = (viewBottom - (topLeft.dy + size.height + 6.0)).clamp(0.0, 320.0);
    final spaceAbove = (topLeft.dy - viewTop - 6.0).clamp(0.0, 320.0);
    final openUpward = spaceBelow < 160.0 && spaceAbove > spaceBelow;
    final maxDropdownHeight = (openUpward ? spaceAbove : spaceBelow).clamp(96.0, 240.0);

    final filtered = _computeFilteredOptions();
    final currentText = widget.controller.text.trim();

    return Positioned(
      width: size.width,
      child: CompositedTransformFollower(
        link: _layerLink,
        showWhenUnlinked: false,
        targetAnchor: openUpward ? Alignment.topLeft : Alignment.bottomLeft,
        followerAnchor: openUpward ? Alignment.bottomLeft : Alignment.topLeft,
        offset: Offset(0, openUpward ? -4 : 4),
        child: TextFieldTapRegion(
          groupId: _tapRegionGroupId,
          child: Material(
            elevation: 8,
            shadowColor: Colors.black.withAlpha(36),
            color: Colors.white,
            borderRadius: BorderRadius.circular(10),
            clipBehavior: Clip.antiAlias,
            child: Container(
              constraints: BoxConstraints(maxHeight: maxDropdownHeight),
              decoration: BoxDecoration(
                color: Colors.white,
                borderRadius: BorderRadius.circular(10),
                border: Border.all(color: const Color(0xFFCBD5E1), width: 1.0),
              ),
              child: filtered.isEmpty
                  ? Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 14),
                      child: Text(
                        widget.emptyOptionsMessage,
                        style: const TextStyle(
                          fontSize: 12,
                          color: Color(0xFF64748B),
                          fontStyle: FontStyle.italic,
                        ),
                        textAlign: TextAlign.center,
                      ),
                    )
                  : ListView.separated(
                      padding: const EdgeInsets.symmetric(vertical: 4),
                      shrinkWrap: true,
                      itemCount: filtered.length,
                      separatorBuilder: (_, _) =>
                          const Divider(height: 1, color: Color(0xFFF1F5F9)),
                      itemBuilder: (ctx, idx) {
                        final opt = filtered[idx];
                        final isSelected =
                            currentText.isNotEmpty && opt.toLowerCase() == currentText.toLowerCase();
                        return InkWell(
                          onTap: () => _selectOption(opt),
                          child: Container(
                            width: double.infinity,
                            color: isSelected ? const Color(0xFFF0F9FF) : Colors.transparent,
                            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                            child: Row(
                              children: [
                                Expanded(
                                  child: Text(
                                    opt,
                                    style: TextStyle(
                                      fontSize: 13,
                                      fontWeight: isSelected ? FontWeight.w600 : FontWeight.w500,
                                      color: isSelected
                                          ? const Color(0xFF0284C7)
                                          : const Color(0xFF0F172A),
                                    ),
                                  ),
                                ),
                                if (isSelected)
                                  const Icon(
                                    Icons.check,
                                    size: 16,
                                    color: Color(0xFF0284C7),
                                  ),
                              ],
                            ),
                          ),
                        );
                      },
                    ),
            ),
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final effectiveSuffix = widget.decoration.suffixIcon ??
        (widget.showToggleButton
            ? IconButton(
                key: widget.toggleButtonKey,
                icon: Icon(
                  _isOpen ? Icons.keyboard_arrow_up : Icons.arrow_drop_down_circle_outlined,
                  size: 18,
                  color: const Color(0xFF0284C7),
                ),
                tooltip: 'Show options',
                onPressed: _toggleFromButton,
              )
            : null);

    return CompositedTransformTarget(
      link: _layerLink,
      child: TextFieldTapRegion(
        groupId: _tapRegionGroupId,
        onTapOutside: (_) => _closeDropdown(),
        child: TextField(
          key: widget.fieldKey,
          controller: widget.controller,
          focusNode: _effectiveFocusNode,
          inputFormatters: widget.inputFormatters,
          textCapitalization: widget.textCapitalization,
          style: widget.style,
          onTap: () {
            if (!_isOpen) {
              _openDropdown(checkExactMatch: true);
            }
          },
          onChanged: (val) {
            _browseAllMode = false;
            if (!_isOpen) {
              _openDropdown(checkExactMatch: false);
            } else {
              _overlayEntry?.markNeedsBuild();
            }
            widget.onChanged?.call(val);
          },
          decoration: widget.decoration.copyWith(suffixIcon: effectiveSuffix),
        ),
      ),
    );
  }
}
