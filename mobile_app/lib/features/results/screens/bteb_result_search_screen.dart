import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:url_launcher/url_launcher.dart';

import '../data/bteb_result.dart';
import '../providers/bteb_result_providers.dart';

/// BTEB-portal-style official result search (Phase D).
///
/// Follows the official portal workflow (https://result.bteb.gov.bd/):
/// Roll + Registration search against the locally imported official gazettes.
/// When a result is not found locally, the official portal is offered as
/// Source 2 — with its CAPTCHA/security check respected (never bypassed).
class BtebResultSearchScreen extends ConsumerStatefulWidget {
  const BtebResultSearchScreen({super.key});

  @override
  ConsumerState<BtebResultSearchScreen> createState() =>
      _BtebResultSearchScreenState();
}

class _BtebResultSearchScreenState extends ConsumerState<BtebResultSearchScreen> {
  final _formKey = GlobalKey<FormState>();
  final _rollController = TextEditingController();
  final _registrationController = TextEditingController();

  @override
  void dispose() {
    _rollController.dispose();
    _registrationController.dispose();
    super.dispose();
  }

  void _submit() {
    FocusScope.of(context).unfocus();
    if (!_formKey.currentState!.validate()) return;
    ref.read(btebSearchProvider.notifier).search(
          roll: _rollController.text.trim(),
          registrationNo: _registrationController.text.trim(),
        );
  }

  @override
  Widget build(BuildContext context) {
    final state = ref.watch(btebSearchProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('BTEB অফিসিয়াল রেজাল্ট')),
      body: SafeArea(
        child: ListView(
          padding: const EdgeInsets.all(16),
          children: [
            _sourceBadge(context),
            const SizedBox(height: 16),
            _searchForm(context, state),
            const SizedBox(height: 16),
            if (state.loading)
              const Padding(
                padding: EdgeInsets.symmetric(vertical: 32),
                child: Center(child: CircularProgressIndicator()),
              )
            else if (state.error != null) ...[
              _errorCard(context),
              const SizedBox(height: 16),
              _officialPortalFallback(context),
            ] else if (state.hits.isEmpty && state.searchedRoll != null) ...[
              _notFoundCard(context, state.searchedRoll!),
              const SizedBox(height: 16),
              _officialPortalFallback(context),
            ] else ...[
              for (final hit in state.hits) ...[
                _marksheetCard(context, hit),
                const SizedBox(height: 16),
              ],
            ],
          ],
        ),
      ),
    );
  }

  Widget _sourceBadge(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: Theme.of(context).colorScheme.primary.withOpacity(0.08),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Row(
        children: [
          Icon(Icons.verified_rounded,
              size: 18, color: Theme.of(context).colorScheme.primary),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              'উৎস: BTEB অফিসিয়াল গেজেট — অ্যাপের ডাটাবেসে সংরক্ষিত অফিসিয়াল ডেটা',
              style: Theme.of(context).textTheme.bodySmall,
            ),
          ),
        ],
      ),
    );
  }

  Widget _searchForm(BuildContext context, BtebSearchState state) {
    return Form(
      key: _formKey,
      child: Container(
        padding: const EdgeInsets.all(16),
        decoration: BoxDecoration(
          color: Theme.of(context).colorScheme.surface,
          borderRadius: BorderRadius.circular(16),
          border: Border.all(color: Theme.of(context).dividerColor),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            TextFormField(
              controller: _rollController,
              keyboardType: TextInputType.number,
              decoration: const InputDecoration(
                labelText: 'রোল নম্বর',
                hintText: 'যেমন: 268805',
                prefixIcon: Icon(Icons.badge_rounded),
              ),
              validator: (v) =>
                  (v == null || v.trim().isEmpty) ? 'রোল নম্বর দিন' : null,
            ),
            const SizedBox(height: 12),
            TextFormField(
              controller: _registrationController,
              keyboardType: TextInputType.number,
              decoration: const InputDecoration(
                labelText: 'রেজিস্ট্রেশন নম্বর (ঐচ্ছিক)',
                prefixIcon: Icon(Icons.app_registration_rounded),
              ),
            ),
            const SizedBox(height: 16),
            FilledButton.icon(
              onPressed: state.loading ? null : _submit,
              icon: const Icon(Icons.search_rounded),
              label: const Text('রেজাল্ট দেখুন'),
            ),
          ],
        ),
      ),
    );
  }

  Widget _errorCard(BuildContext context) {
    return Card(
      color: Theme.of(context).colorScheme.errorContainer,
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Text(
          'রেজাল্ট আনা যায়নি — ইন্টারনেট সংযোগ পরীক্ষা করে আবার চেষ্টা করুন।',
          style: TextStyle(color: Theme.of(context).colorScheme.onErrorContainer),
        ),
      ),
    );
  }

  Widget _notFoundCard(BuildContext context, String roll) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(children: [
              Icon(Icons.search_off_rounded,
                  color: Theme.of(context).colorScheme.error),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  '"$roll" রোলের কোনো ফলাফল ডাটাবেসে পাওয়া যায়নি।',
                  style: Theme.of(context).textTheme.titleSmall,
                ),
              ),
            ]),
            const SizedBox(height: 8),
            Text(
              'এই ফলাফলটি এখনো অফিসিয়াল গেজেট থেকে সংগ্রহ করা না হতে পারে। '
              'নিচের অফিসিয়াল BTEB পোর্টালে সরাসরি খুঁজে দেখতে পারেন।',
              style: Theme.of(context).textTheme.bodySmall,
            ),
          ],
        ),
      ),
    );
  }

  /// Source 2 — the official portal. We never bypass its CAPTCHA/security
  /// check; the student searches there directly with their own input.
  Widget _officialPortalFallback(BuildContext context) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(children: [
              Icon(Icons.public_rounded,
                  color: Theme.of(context).colorScheme.primary),
              const SizedBox(width: 8),
              Expanded(
                child: Text('অফিসিয়াল BTEB রেজাল্ট পোর্টাল',
                    style: Theme.of(context).textTheme.titleSmall),
              ),
            ]),
            const SizedBox(height: 8),
            Text(
              'result.bteb.gov.bd — সেখানে পরীক্ষা, কারিকুলাম, সেমিস্টার, সাল, '
              'রোল ও রেজিস্ট্রেশন দিয়ে সার্চ করুন। সিকিউরিটি চেক (CAPTCHA) '
              'সম্পূর্ণ করতে হতে পারে।',
              style: Theme.of(context).textTheme.bodySmall,
            ),
            const SizedBox(height: 12),
            OutlinedButton.icon(
              onPressed: () async {
                final uri = Uri.parse('https://result.bteb.gov.bd/');
                await launchUrl(uri, mode: LaunchMode.externalApplication);
              },
              icon: const Icon(Icons.open_in_new_rounded),
              label: const Text('অফিসিয়াল পোর্টাল খুলুন'),
            ),
          ],
        ),
      ),
    );
  }

  Widget _marksheetCard(BuildContext context, BtebSearchHit hit) {
    final theme = Theme.of(context);
    final passed = hit.status == 'pass';
    final score = hit.headlineScore;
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
            padding: const EdgeInsets.all(16),
            decoration: BoxDecoration(
              color: passed
                  ? theme.colorScheme.primary.withOpacity(0.08)
                  : theme.colorScheme.error.withOpacity(0.08),
              borderRadius: const BorderRadius.vertical(top: Radius.circular(16)),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Icon(
                      passed ? Icons.emoji_events_rounded : Icons.info_rounded,
                      color: passed
                          ? theme.colorScheme.primary
                          : theme.colorScheme.error,
                    ),
                    const SizedBox(width: 8),
                    Text(
                      _statusLabel(hit.status),
                      style: theme.textTheme.titleMedium
                          ?.copyWith(fontWeight: FontWeight.w700),
                    ),
                    const Spacer(),
                    if (score != null)
                      Text(
                        score.toStringAsFixed(2),
                        style: theme.textTheme.headlineSmall?.copyWith(
                          fontWeight: FontWeight.w800,
                          color: theme.colorScheme.primary,
                        ),
                      ),
                  ],
                ),
                if (hit.cgpa != null)
                  Text('CGPA', style: theme.textTheme.bodySmall)
                else if (hit.gpa != null)
                  Text('GPA (এই পরীক্ষার)', style: theme.textTheme.bodySmall),
              ],
            ),
          ),
          Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                _infoRow(theme, 'রোল', hit.roll),
                if (hit.registrationNo != null)
                  _infoRow(theme, 'রেজিস্ট্রেশন', hit.registrationNo!),
                if (hit.name != null) _infoRow(theme, 'নাম', hit.name!),
                if (hit.institute != null)
                  _infoRow(theme, 'প্রতিষ্ঠান', hit.institute!),
                if (hit.exam?.examYear != null)
                  _infoRow(theme, 'পরীক্ষার সাল', '${hit.exam!.examYear}'),
                if (hit.exam?.semester != null)
                  _infoRow(theme, 'সেমিস্টার', '${hit.exam!.semester}'),
                if (hit.exam?.examSession != null)
                  _infoRow(theme, 'সেশন', hit.exam!.examSession!),
                if (hit.exam?.resultType == 'rescrutiny')
                  _infoRow(theme, 'ধরন', 'পুনঃস্ক্রুটিনি ফলাফল'),
                if (hit.exam?.resultType == 'revised')
                  _infoRow(theme, 'ধরন', 'সংশোধিত ফলাফল'),
                if (hit.subjects.isNotEmpty) ...[
                  const SizedBox(height: 8),
                  Text('বিষয়ভিত্তিক ফলাফল', style: theme.textTheme.titleSmall),
                  const SizedBox(height: 8),
                  ...hit.subjects.map((s) => Padding(
                        padding: const EdgeInsets.only(bottom: 4),
                        child: Row(
                          children: [
                            Expanded(child: Text(s.label,
                                style: theme.textTheme.bodySmall)),
                            if (s.grade != null)
                              Container(
                                padding: const EdgeInsets.symmetric(
                                    horizontal: 8, vertical: 2),
                                decoration: BoxDecoration(
                                  color: s.grade == 'F'
                                      ? theme.colorScheme.error.withOpacity(0.12)
                                      : theme.colorScheme.primary
                                          .withOpacity(0.12),
                                  borderRadius: BorderRadius.circular(8),
                                ),
                                child: Text(s.grade!,
                                    style: theme.textTheme.labelMedium),
                              ),
                          ],
                        ),
                      )),
                ],
                const Divider(height: 24),
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        'যাচাই স্ট্যাটাস: অফিসিয়াল BTEB গেজেট PDF থেকে সংগৃহীত',
                        style: theme.textTheme.bodySmall,
                      ),
                    ),
                    if (hit.exam?.sourceUrl != null)
                      IconButton(
                        tooltip: 'মূল PDF দেখুন',
                        onPressed: () async {
                          final uri = Uri.parse(hit.exam!.sourceUrl);
                          if (await canLaunchUrl(uri)) {
                            await launchUrl(uri,
                                mode: LaunchMode.externalApplication);
                          }
                        },
                        icon: const Icon(Icons.picture_as_pdf_rounded),
                      ),
                  ],
                ),
                const SizedBox(height: 4),
                SizedBox(
                  width: double.infinity,
                  child: OutlinedButton.icon(
                    onPressed: () => context
                        .push('/results/bteb-marksheet/${hit.roll}'),
                    icon: const Icon(Icons.receipt_long_rounded, size: 18),
                    label: const Text('সম্পূর্ণ মার্কশিট দেখুন'),
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  String _statusLabel(String? status) {
    switch (status) {
      case 'pass':
        return 'উত্তীর্ণ';
      case 'fail':
        return 'অকৃতকার্য';
      case 'referred':
      case 'refer': // legacy value imported before the rename
        return 'রেফার্ড (আংশিক অকৃতকার্য)';
      default:
        return 'ফলাফল পাওয়া গেছে';
    }
  }

  Widget _infoRow(ThemeData theme, String label, String value) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 4),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 110,
            child: Text(label, style: theme.textTheme.bodySmall),
          ),
          Expanded(
            child: Text(value,
                style: theme.textTheme.bodyMedium
                    ?.copyWith(fontWeight: FontWeight.w600)),
          ),
        ],
      ),
    );
  }
}
