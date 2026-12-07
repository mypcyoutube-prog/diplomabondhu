import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:url_launcher/url_launcher.dart';

import '../data/bteb_result.dart';
import '../providers/bteb_result_providers.dart';

/// Full official BTEB marksheet — mirrors the layout of the well-known BTEB
/// result sites: per-semester cards (newest first), a green "উত্তীর্ণ" badge
/// with GPA when passed, a red "N সাবজেক্ট এখনো পাস বাকি" badge otherwise,
/// publish date with an "ago" line, and refer→pass history kept visible.
///
/// Every value comes from the official gazettes — nothing is invented.
class BtebMarksheetScreen extends ConsumerWidget {
  final String roll;
  const BtebMarksheetScreen({super.key, required this.roll});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final theme = Theme.of(context);
    final msAsync = ref.watch(btebMarksheetProvider(roll));

    return Scaffold(
      appBar: AppBar(title: const Text('অফিসিয়াল মার্কশিট')),
      body: msAsync.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => Center(
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Text('মার্কশিট লোড করা যায়নি:\n$e',
                textAlign: TextAlign.center, style: theme.textTheme.bodyMedium),
          ),
        ),
        data: (ms) {
          // newest semester first
          final sems = [...ms.semesters]..sort((a, b) =>
              (b.semester ?? 0).compareTo(a.semester ?? 0));
          return ListView(
            padding: const EdgeInsets.all(16),
            children: [
              _headerCard(context, theme, ms),
              const SizedBox(height: 12),
              if (ms.yetToPassCount > 0) ...[
                _badgeCard(
                  theme,
                  color: theme.colorScheme.error,
                  icon: Icons.error_outline_rounded,
                  text:
                      '${ms.yetToPassCount} সাবজেক্ট এখনো পাস বাকি',
                  detail: 'কোড: ${ms.yetToPassCodes.join(', ')}',
                ),
                const SizedBox(height: 12),
              ] else if (sems.isNotEmpty) ...[
                _badgeCard(
                  theme,
                  color: const Color(0xFF2E7D32),
                  icon: Icons.check_circle_rounded,
                  text: 'সব প্রকাশিত সেমেস্টারে উত্তীর্ণ',
                ),
                const SizedBox(height: 12),
              ],
              ...sems.map((s) => Padding(
                    padding: const EdgeInsets.only(bottom: 12),
                    child: _semesterCard(context, theme, s),
                  )),
              _sourceFooter(theme),
            ],
          );
        },
      ),
    );
  }

  Widget _headerCard(BuildContext context, ThemeData theme, BtebMarksheet ms) {
    return Container(
      decoration: BoxDecoration(
        color: theme.colorScheme.surface,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: theme.dividerColor),
      ),
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text('# ${ms.roll}',
              style: theme.textTheme.headlineSmall
                  ?.copyWith(fontWeight: FontWeight.w800)),
          if (ms.curriculumSlug != null)
            Text(_curriculumTitle(ms.curriculumSlug!),
                style: theme.textTheme.titleMedium),
          if (ms.institute != null)
            Padding(
              padding: const EdgeInsets.only(top: 4),
              child: Text(ms.institute!,
                  style: theme.textTheme.bodySmall
                      ?.copyWith(color: theme.colorScheme.onSurfaceVariant)),
            ),
        ],
      ),
    );
  }

  Widget _badgeCard(ThemeData theme,
      {required Color color,
      required IconData icon,
      required String text,
      String? detail}) {
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: color.withOpacity(0.08),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: color.withOpacity(0.4)),
      ),
      child: Row(
        children: [
          Icon(icon, color: color),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(text,
                    style: theme.textTheme.titleMedium?.copyWith(
                        fontWeight: FontWeight.w700, color: color)),
                if (detail != null)
                  Text(detail,
                      style: theme.textTheme.bodySmall
                          ?.copyWith(color: theme.colorScheme.onSurfaceVariant)),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _semesterCard(
      BuildContext context, ThemeData theme, BtebMarksheetSemester s) {
    final passed = s.passed;
    final accent = passed ? const Color(0xFF2E7D32) : theme.colorScheme.error;
    final score = s.cgpa ?? s.gpa;
    return Container(
      decoration: BoxDecoration(
        color: theme.colorScheme.surface,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: theme.dividerColor),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Container(
            padding: const EdgeInsets.all(14),
            decoration: BoxDecoration(
              color: accent.withOpacity(0.07),
              borderRadius: const BorderRadius.vertical(top: Radius.circular(16)),
            ),
            child: Row(
              children: [
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        s.semester != null ? '${s.semester}ম সেমেস্টার' : 'সেমেস্টার',
                        style: theme.textTheme.titleMedium
                            ?.copyWith(fontWeight: FontWeight.w700),
                      ),
                      const SizedBox(height: 2),
                      Text(
                        _publishedLine(s.publishedAt),
                        style: theme.textTheme.bodySmall
                            ?.copyWith(color: theme.colorScheme.onSurfaceVariant),
                      ),
                      if (s.source == 'cumulative') ...[
                        const SizedBox(height: 2),
                        Text(
                          'কিউমুলেটিভ রেজাল্ট বুক থেকে (সব সেমিস্টার একসাথে)',
                          style: theme.textTheme.bodySmall?.copyWith(
                              color: theme.colorScheme.onSurfaceVariant,
                              fontStyle: FontStyle.italic),
                        ),
                      ],
                    ],
                  ),
                ),
                Column(
                  crossAxisAlignment: CrossAxisAlignment.end,
                  children: [
                    if (passed)
                      _chip(theme, accent, 'উত্তীর্ণ')
                    else if (s.pendingSubjects.isEmpty)
                      // Cumulative-book rows carry no per-semester codes —
                      // the board marks the whole semester not passed.
                      _chip(theme, accent, s.status == 'fail' ? 'ফেল' : 'রেফার্ড')
                    else
                      _chip(
                          theme,
                          accent,
                          s.pendingSubjects.length == 1
                              ? '১ সাবজেক্ট বাকি'
                              : '${_bnNumber(s.pendingSubjects.length)} সাবজেক্ট বাকি'),
                    if (score != null) ...[
                      const SizedBox(height: 6),
                      Text(score.toStringAsFixed(2),
                          style: theme.textTheme.headlineSmall?.copyWith(
                              fontWeight: FontWeight.w800, color: accent)),
                    ],
                  ],
                ),
              ],
            ),
          ),
          Padding(
            padding: const EdgeInsets.all(14),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                if (s.pendingSubjects.isNotEmpty) ...[
                  Text('এখনো পাস বাকি (অফিসিয়াল কোড):',
                      style: theme.textTheme.titleSmall
                          ?.copyWith(color: theme.colorScheme.error)),
                  const SizedBox(height: 6),
                  Wrap(
                    spacing: 6,
                    runSpacing: 6,
                    children: s.pendingSubjects
                        .map((c) => _codeChip(theme, theme.colorScheme.error, c))
                        .toList(),
                  ),
                ],
                if (s.clearedSubjects.isNotEmpty) ...[
                  if (s.pendingSubjects.isNotEmpty) const SizedBox(height: 10),
                  Text('আগে রেফার্ড ছিল → এখন ক্লিয়ার:',
                      style: theme.textTheme.titleSmall
                          ?.copyWith(color: const Color(0xFF2E7D32))),
                  const SizedBox(height: 6),
                  Wrap(
                    spacing: 6,
                    runSpacing: 6,
                    children: s.clearedSubjects
                        .map((c) => _codeChip(theme, const Color(0xFF2E7D32), c))
                        .toList(),
                  ),
                ],
                if (s.subjects.isNotEmpty && s.passed) ...[
                  const SizedBox(height: 10),
                  ...s.subjects.map((sub) => Padding(
                        padding: const EdgeInsets.only(bottom: 4),
                        child: Row(
                          children: [
                            Expanded(
                                child: Text(
                                    [sub.code, sub.name]
                                        .whereType<String>()
                                        .where((p) => p.isNotEmpty)
                                        .join(' — '),
                                    style: theme.textTheme.bodySmall)),
                            if (sub.grade != null)
                              Text(sub.grade!,
                                  style: theme.textTheme.bodySmall?.copyWith(
                                      fontWeight: FontWeight.w700,
                                      color: accent)),
                          ],
                        ),
                      )),
                ],
                if (s.history.length > 1) ...[
                  const SizedBox(height: 10),
                  Theme(
                    data: theme.copyWith(dividerColor: Colors.transparent),
                    child: ExpansionTile(
                      tilePadding: EdgeInsets.zero,
                      childrenPadding: EdgeInsets.zero,
                      title: Text(
                          'পুরনো গেজেটের ইতিহাস (${s.history.length}টি এন্ট্রি)',
                          style: theme.textTheme.titleSmall),
                      children: s.history.map((h) => Padding(
                            padding: const EdgeInsets.only(bottom: 6),
                            child: Row(
                              children: [
                                Expanded(
                                  child: Text(
                                    '${h.examYear ?? '?'} • ${_statusLabel(h.status)}'
                                    ' • ${h.subjects.length}টি সাবজেক্ট',
                                    style: theme.textTheme.bodySmall?.copyWith(
                                        color:
                                            theme.colorScheme.onSurfaceVariant),
                                  ),
                                ),
                              ],
                            ),
                          )).toList(),
                    ),
                  ),
                ],
                Align(
                  alignment: Alignment.centerLeft,
                  child: TextButton.icon(
                    onPressed: s.sourceUrl == null
                        ? null
                        : () async {
                            final uri = Uri.parse(s.sourceUrl!);
                            if (await canLaunchUrl(uri)) {
                              await launchUrl(uri,
                                  mode: LaunchMode.externalApplication);
                            }
                          },
                    icon: const Icon(Icons.verified_rounded, size: 16),
                    label: const Text('অফিসিয়াল সোর্স'),
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _chip(ThemeData theme, Color color, String text) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
      decoration: BoxDecoration(
        color: color.withOpacity(0.12),
        borderRadius: BorderRadius.circular(999),
      ),
      child: Text(text,
          style: theme.textTheme.labelMedium
              ?.copyWith(fontWeight: FontWeight.w700, color: color)),
    );
  }

  Widget _codeChip(ThemeData theme, Color color, String code) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(
        color: color.withOpacity(0.10),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: color.withOpacity(0.4)),
      ),
      child: Text(code,
          style: theme.textTheme.labelLarge
              ?.copyWith(fontWeight: FontWeight.w700, color: color)),
    );
  }

  Widget _sourceFooter(ThemeData theme) {
    return Padding(
      padding: const EdgeInsets.only(top: 4, bottom: 16),
      child: Text(
        'সব তথ্য BTEB-এর অফিসিয়াল গেজেট থেকে সংগৃহীত। ভুল পাওয়া গেলে বোর্ডের '
        'প্রকাশিত মূল গেজেটই চূড়ান্ত — এই অ্যাপ কোনো ফলাফল নিজে থেকে বানায় না।',
        textAlign: TextAlign.center,
        style: theme.textTheme.bodySmall
            ?.copyWith(color: theme.colorScheme.onSurfaceVariant),
      ),
    );
  }

  String _statusLabel(String? status) {
    switch (status) {
      case 'pass':
        return 'উত্তীর্ণ';
      case 'fail':
        return 'ব্যর্থ';
      case 'referred':
      case 'refer':
        return 'রেফার্ড';
      default:
        return 'অজানা';
    }
  }

  String _curriculumTitle(String slug) {
    switch (slug) {
      case 'diploma-in-engineering':
        return 'Diploma in Engineering';
      case 'diploma-in-textile':
        return 'Diploma in Textile Engineering';
      case 'diploma-in-agriculture':
        return 'Diploma in Agriculture';
      case 'diploma-in-fisheries':
        return 'Diploma in Fisheries';
      case 'diploma-in-livestock':
        return 'Diploma in Livestock';
      case 'diploma-in-forestry':
        return 'Diploma in Forestry';
      case 'diploma-in-medical-technology':
        return 'Diploma in Medical Technology';
      default:
        return slug;
    }
  }

  String _publishedLine(String? publishedAt) {
    if (publishedAt == null) return 'প্রকাশের তারিখ অজানা';
    final d = DateTime.tryParse(publishedAt)?.toLocal();
    if (d == null) return 'প্রকাশের তারিখ অজানা';
    final now = DateTime.now();
    final diff = now.difference(d);
    String ago;
    if (diff.inDays >= 365) {
      final y = (diff.inDays / 365).floor();
      ago = '$y বছর আগে';
    } else if (diff.inDays >= 30) {
      final m = (diff.inDays / 30).floor();
      ago = '$m মাস আগে';
    } else if (diff.inDays >= 1) {
      ago = '${diff.inDays} দিন আগে';
    } else {
      ago = 'আজ';
    }
    return '${d.day}/${d.month}/${d.year} • $ago';
  }

  String _bnNumber(int n) {
    const digits = ['০', '১', '২', '৩', '৪', '৫', '৬', '৭', '৮', '৯'];
    return n.toString().split('').map((c) => digits[int.parse(c)]).join();
  }
}
