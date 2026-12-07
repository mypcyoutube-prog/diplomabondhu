import '../../../core/api/api_client.dart';
import 'bteb_result.dart';

/// Repository for the official BTEB result search (Phase D) — talks to the
/// Node API which only serves records extracted from the official gazettes.
class BtebResultRepository {
  final ApiClient _client;

  BtebResultRepository(this._client);

  Future<List<BtebSearchHit>> search({
    required String roll,
    String? registrationNo,
  }) async {
    final res = await _client.getMap('/bteb/search', query: {
      'roll': roll,
      if (registrationNo != null && registrationNo.isNotEmpty)
        'registrationNo': registrationNo,
    });
    return (res.data['items'] as List? ?? [])
        .map((e) => BtebSearchHit.fromJson(e as Map<String, dynamic>))
        .toList();
  }

  Future<BtebSearchMeta> meta() async {
    final res = await _client.getMap('/bteb/meta');
    return BtebSearchMeta.fromJson(res.data);
  }
}

  /// Full official marksheet for a roll: latest gazette wins per semester,
  /// older gazettes stay in history (ref → pass), plus the honest
  /// "yet to pass" badge data.
  Future<BtebMarksheet> marksheet(String roll) async {
    final res = await _client.getMap('/bteb/marksheet/$roll');
    return BtebMarksheet.fromJson(res.data);
  }
