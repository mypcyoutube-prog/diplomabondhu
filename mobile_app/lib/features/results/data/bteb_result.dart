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
