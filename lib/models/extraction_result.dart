import 'package:flutter/foundation.dart';



/// Status of the data extraction process for an image.

enum ExtractionStatus {

  completed,

  partial,

  failed,

}



/// Represents the extracted structured data resulting from dynamic OCR layout parsing.

@immutable

class ExtractionResult {

  /// Structured key-value mapping of field keys to extracted text.

  final Map<String, String> data;



  /// Keys of required fields that could not be parsed (if validating against a schema).

  final List<String> missingFields;



  /// Full raw recognized text from ML Kit.

  final String rawText;



  /// Overall status of this extraction.

  final ExtractionStatus status;



  /// Optional error or warning message.

  final String? message;



  /// Structured error code (e.g. 'INVALID_LR').

  final String? errorCode;



  /// True if the document was rejected as an invalid LR.

  bool get isInvalidLr => errorCode == 'INVALID_LR';

  /// True if multiple different LR documents were detected in a single upload batch.
  bool get isMultipleLrs =>
      errorCode == 'MULTIPLE_LRS' ||
      (errorCode != 'MULTI_LR_FAILED' && message != null && message!.contains('Multiple LR'));

  /// True if the upload batch exceeded the 15-page limit.
  bool get isPageLimitExceeded => errorCode == 'PAGE_LIMIT_EXCEEDED' || (message != null && (message!.contains('15 pages') || message!.contains('Page Limit Exceeded')));



  /// Detected column headers if a tabular structure is present.

  final List<String> tableHeaders;



  /// Detected table rows (2D grid of rows and columns).

  final List<List<String>> tableRows;



  /// Detected document structure type: 'table', 'form', 'mixed', or 'text'.

  final String structureType;

  final Map<String, dynamic>? ewaybillEnrichment;

  /// Populated when a single PDF upload contains multiple distinct LRs.
  final List<ExtractionResult> multiDocuments;

  /// Populated when one or more LR groups in a multi-LR PDF failed extraction.
  final String? multiLrWarning;

  const ExtractionResult({

    required this.data,

    required this.missingFields,

    required this.rawText,

    required this.status,

    this.message,

    this.errorCode,

    this.tableHeaders = const [],

    this.tableRows = const [],

    this.structureType = 'form',

    this.ewaybillEnrichment,

    this.multiDocuments = const [],

    this.multiLrWarning,

  });



  /// True if the image contains a multi-column or multi-row table.

  bool get hasTable => tableRows.isNotEmpty && tableHeaders.isNotEmpty;



  /// Factory for an empty/failed extraction result.

  factory ExtractionResult.failure({

    required String errorMessage,

    String rawText = '',

    String? errorCode,

  }) {

    return ExtractionResult(

      data: const {},

      missingFields: const [],

      rawText: rawText,

      status: ExtractionStatus.failed,

      message: errorMessage,

      errorCode: errorCode,

      tableHeaders: const [],

      tableRows: const [],

      structureType: 'text',

    );

  }



  /// Factory for a successful extraction result with dynamic structure support.

  factory ExtractionResult.success({

    required Map<String, String> data,

    required List<String> missingFields,

    required String rawText,

    List<String> tableHeaders = const [],

    List<List<String>> tableRows = const [],

    String structureType = 'form',

    String? message,

    Map<String, dynamic>? ewaybillEnrichment,

    List<ExtractionResult> multiDocuments = const [],

    String? multiLrWarning,

  }) {

    final status = missingFields.isEmpty

        ? ExtractionStatus.completed

        : ExtractionStatus.partial;

    return ExtractionResult(

      data: data,

      missingFields: missingFields,

      rawText: rawText,

      status: status,

      message: message,

      tableHeaders: tableHeaders,

      tableRows: tableRows,

      structureType: structureType,

      ewaybillEnrichment: ewaybillEnrichment,

      multiDocuments: multiDocuments,

      multiLrWarning: multiLrWarning,

    );

  }



  ExtractionResult copyWith({

    Map<String, String>? data,

    List<String>? missingFields,

    String? rawText,

    ExtractionStatus? status,

    String? message,

    List<String>? tableHeaders,

    List<List<String>>? tableRows,

    String? structureType,

    Map<String, dynamic>? ewaybillEnrichment,

  }) {

    return ExtractionResult(

      data: data ?? this.data,

      missingFields: missingFields ?? this.missingFields,

      rawText: rawText ?? this.rawText,

      status: status ?? this.status,

      message: message ?? this.message,

      tableHeaders: tableHeaders ?? this.tableHeaders,

      tableRows: tableRows ?? this.tableRows,

      structureType: structureType ?? this.structureType,

      ewaybillEnrichment: ewaybillEnrichment ?? this.ewaybillEnrichment,

    );

  }

}

