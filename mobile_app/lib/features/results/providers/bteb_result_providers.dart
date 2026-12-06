import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../core/providers.dart';
import '../data/bteb_result.dart';
import '../data/bteb_result_repository.dart';

final btebResultRepositoryProvider = Provider<BtebResultRepository>((ref) {
  return BtebResultRepository(ref.watch(apiClientProvider));
});

/// Real search-form metadata from the database (curriculums + exam years that
/// actually exist in the imported official gazettes).
final btebSearchMetaProvider = FutureProvider<BtebSearchMeta>((ref) {
  return ref.watch(btebResultRepositoryProvider).meta();
});

/// Search state — not a FutureProvider so a new search can be triggered
/// imperatively from the form submit.
class BtebSearchState {
  final bool loading;
  final Object? error;
  final List<BtebSearchHit> hits;
  final String? searchedRoll;

  const BtebSearchState({
    this.loading = false,
    this.error,
    this.hits = const [],
    this.searchedRoll,
  });

  BtebSearchState copyWith({
    bool? loading,
    Object? error,
    List<BtebSearchHit>? hits,
    String? searchedRoll,
  }) {
    return BtebSearchState(
      loading: loading ?? this.loading,
      error: error,
      hits: hits ?? this.hits,
      searchedRoll: searchedRoll ?? this.searchedRoll,
    );
  }
}

class BtebSearchController extends StateNotifier<BtebSearchState> {
  final BtebResultRepository _repository;

  BtebSearchController(this._repository) : super(const BtebSearchState());

  Future<void> search({
    required String roll,
    String? registrationNo,
  }) async {
    state = state.copyWith(loading: true, error: null, searchedRoll: roll);
    try {
      final hits = await _repository.search(
        roll: roll,
        registrationNo: registrationNo,
      );
      state = state.copyWith(loading: false, hits: hits);
    } catch (e) {
      state = state.copyWith(loading: false, error: e, hits: const []);
    }
  }
}

final btebSearchProvider =
    StateNotifierProvider<BtebSearchController, BtebSearchState>((ref) {
  return BtebSearchController(ref.watch(btebResultRepositoryProvider));
});
