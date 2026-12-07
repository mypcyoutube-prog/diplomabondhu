/// Official BTEB result search models (Phase D).
///
/// Every field maps 1:1 to data extracted from the official BTEB gazettes —
/// values absent from the source PDF stay null and are never invented.

class BtebExamInfo {
  final String sourceUrl;
  final String resultType;
  final String? curriculumSlug;
  final int? examYear;
  final int? semester;
  final String? examSession;

  const BtebExamInfo({
    required this.sourceUrl,
    required this.resultType,
    this.curriculumSlug,
    this.examYear,
    this.semester,
    this.examSession,
  });

  factory BtebExamInfo.fromJson(Map<String, dynamic> json) => BtebExamInfo(
        sourceUrl: json['sourceUrl'] as String? ?? '',
        resultType: json['resultType'] as String? ?? 'regular',
        curriculumSlug: json['curriculumSlug'] as String?,
        examYear: (json['examYear'] as num?)?.toInt(),
        semester: (json['semester'] as num?)?.toInt(),
        examSession: json['examSession'] as String?,
      );
}

class BtebSubject {
  final String? code;
  final String? name;
  final String? grade;
  final String? type;

  const BtebSubject({this.code, this.name, this.grade, this.type});

  factory BtebSubject.fromJson(Map<String, dynamic> json) => BtebSubject(
        code: json['code'] as String?,
        name: json['name'] as String?,
        grade: json['grade'] as String?,
        type: json['type'] as String?,
      );

  String get label {
    final parts = <String>[
      if (code != null && code!.isNotEmpty) code!,
      if (name != null && name!.isNotEmpty) name!,
    ];
    final base = parts.isNotEmpty ? parts.join(' — ') : 'Subject';
    if (type != null && type!.isNotEmpty) return '$base ($type)';
    return base;
  }
}

class BtebSearchHit {
  final String id;
  final String roll;
  final String? registrationNo;
  final String? name;
  final String? institute;
  final String? instituteCode;
  final double? gpa;
  final double? cgpa;
  final String? status;
  final List<BtebSubject> subjects;
  final BtebExamInfo? exam;

  const BtebSearchHit({
    required this.id,
    required this.roll,
    this.registrationNo,
    this.name,
    this.institute,
    this.instituteCode,
    this.gpa,
    this.cgpa,
    this.status,
    this.subjects = const [],
    this.exam,
  });

  factory BtebSearchHit.fromJson(Map<String, dynamic> json) => BtebSearchHit(
        id: json['_id'] as String,
        roll: json['roll'] as String? ?? '',
        registrationNo: json['registrationNo'] as String?,
        name: json['name'] as String?,
        institute: json['institute'] as String?,
        instituteCode: json['instituteCode'] as String?,
        gpa: (json['gpa'] as num?)?.toDouble(),
        cgpa: (json['cgpa'] as num?)?.toDouble(),
        status: json['status'] as String?,
        subjects: (json['subjects'] as List? ?? [])
            .map((e) => BtebSubject.fromJson(e as Map<String, dynamic>))
            .toList(),
        exam: json['exam'] is Map<String, dynamic>
            ? BtebExamInfo.fromJson(json['exam'] as Map<String, dynamic>)
            : null,
      );

  /// CGPA is preferred for diploma students; GPA is shown separately and
  /// never as a CGPA substitute.
  double? get headlineScore => cgpa ?? gpa;
}

class BtebCurriculum {
  final String slug;
  final String name;

  const BtebCurriculum({required this.slug, required this.name});

  factory BtebCurriculum.fromJson(Map<String, dynamic> json) =>
      BtebCurriculum(
        slug: json['slug'] as String? ?? '',
        name: json['name'] as String? ?? '',
      );
}

class BtebSearchMeta {
  final List<BtebCurriculum> curriculums;
  final List<int> examYears;

  const BtebSearchMeta({
    required this.curriculums,
    required this.examYears,
  });

  factory BtebSearchMeta.fromJson(Map<String, dynamic> json) => BtebSearchMeta(
        curriculums: (json['curriculums'] as List? ?? [])
            .map((e) => BtebCurriculum.fromJson(e as Map<String, dynamic>))
            .toList(),
        examYears: (json['examYears'] as List? ?? [])
            .map((e) => (e as num).toInt())
            .toList(),
      );
}

/* ---- Official marksheet (latest-per-semester + refer history) ---- */

class BtebMarksheetSubject {
  final String? code;
  final String? name;
  final String? grade;
  final num? gpa;

  const BtebMarksheetSubject({this.code, this.name, this.grade, this.gpa});

  factory BtebMarksheetSubject.fromJson(Map<String, dynamic> json) =>
      BtebMarksheetSubject(
        code: json['code'] as String?,
        name: json['name'] as String?,
        grade: json['grade'] as String?,
        gpa: json['gpa'] as num?,
      );
}

class BtebMarksheetHistoryRow {
  final int? examYear;
  final int? semester;
  final String? status;
  final num? gpa;
  final List<BtebMarksheetSubject> subjects;
  final String? publishedAt;
  final String? sourceUrl;

  const BtebMarksheetHistoryRow({
    this.examYear,
    this.semester,
    this.status,
    this.gpa,
    this.subjects = const [],
    this.publishedAt,
    this.sourceUrl,
  });

  factory BtebMarksheetHistoryRow.fromJson(Map<String, dynamic> json) =>
      BtebMarksheetHistoryRow(
        examYear: (json['examYear'] as num?)?.toInt(),
        semester: (json['semester'] as num?)?.toInt(),
        status: json['status'] as String?,
        gpa: json['gpa'] as num?,
        subjects: (json['subjects'] as List? ?? [])
            .map((e) => BtebMarksheetSubject.fromJson(e as Map<String, dynamic>))
            .toList(),
        publishedAt: json['publishedAt'] as String?,
        sourceUrl: json['sourceUrl'] as String?,
      );
}

class BtebMarksheetSemester {
  final String key;
  final String? curriculumSlug;
  final int? semester;
  final int? examYear;
  final String? status;
  final num? gpa;
  final num? cgpa;
  final String? institute;
  final List<BtebMarksheetSubject> subjects;
  final List<String> pendingSubjects;
  final List<String> clearedSubjects;
  final String? publishedAt;
  final String? sourceUrl;
  final List<BtebMarksheetHistoryRow> history;
  /// 'cumulative' = surfaced from the institute-wise gpa-map result book.
  final String? source;

  const BtebMarksheetSemester({
    required this.key,
    this.curriculumSlug,
    this.semester,
    this.examYear,
    this.status,
    this.gpa,
    this.cgpa,
    this.institute,
    this.subjects = const [],
    this.pendingSubjects = const [],
    this.clearedSubjects = const [],
    this.publishedAt,
    this.sourceUrl,
    this.history = const [],
    this.source,
  });

  bool get passed => status == 'pass';

  factory BtebMarksheetSemester.fromJson(Map<String, dynamic> json) =>
      BtebMarksheetSemester(
        key: json['key'] as String? ?? '',
        curriculumSlug: json['curriculumSlug'] as String?,
        semester: (json['semester'] as num?)?.toInt(),
        examYear: (json['examYear'] as num?)?.toInt(),
        status: json['status'] as String?,
        gpa: json['gpa'] as num?,
        cgpa: json['cgpa'] as num?,
        institute: json['institute'] as String?,
        subjects: (json['subjects'] as List? ?? [])
            .map((e) => BtebMarksheetSubject.fromJson(e as Map<String, dynamic>))
            .toList(),
        pendingSubjects:
            (json['pendingSubjects'] as List? ?? []).map((e) => e as String).toList(),
        clearedSubjects:
            (json['clearedSubjects'] as List? ?? []).map((e) => e as String).toList(),
        publishedAt: json['publishedAt'] as String?,
        sourceUrl: json['sourceUrl'] as String?,
        history: (json['history'] as List? ?? [])
            .map((e) => BtebMarksheetHistoryRow.fromJson(e as Map<String, dynamic>))
            .toList(),
        source: json['source'] as String?,
      );
}

class BtebMarksheet {
  final String roll;
  final String? name;
  final String? curriculumSlug;
  final String? institute;
  final List<BtebMarksheetSemester> semesters;
  final List<String> yetToPassCodes;
  final int yetToPassCount;

  const BtebMarksheet({
    required this.roll,
    this.name,
    this.curriculumSlug,
    this.institute,
    this.semesters = const [],
    this.yetToPassCodes = const [],
    this.yetToPassCount = 0,
  });

  factory BtebMarksheet.fromJson(Map<String, dynamic> json) => BtebMarksheet(
        roll: json['roll'] as String? ?? '',
        name: json['name'] as String?,
        curriculumSlug: json['curriculumSlug'] as String?,
        institute: json['institute'] as String?,
        semesters: (json['semesters'] as List? ?? [])
            .map((e) => BtebMarksheetSemester.fromJson(e as Map<String, dynamic>))
            .toList(),
        yetToPassCodes:
            (json['yetToPassCodes'] as List? ?? []).map((e) => e as String).toList(),
        yetToPassCount: (json['yetToPassCount'] as num?)?.toInt() ?? 0,
      );
}
