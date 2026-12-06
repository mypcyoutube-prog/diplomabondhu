import 'package:flutter/foundation.dart' show kIsWeb;

/// API base URL.
///
/// - Android emulator reaches host machine via 10.0.2.2.
/// - Chrome/web runs on the same machine, so localhost works.
/// - Both can be overridden at build/run time with:
///   --dart-define=API_BASE_URL=http://<host>:4100/api/v1
class Env {
  static const apiBaseUrl = String.fromEnvironment(
    'API_BASE_URL',
    defaultValue: kIsWeb
        ? 'http://localhost:4100/api/v1'
        : 'http://10.0.2.2:4100/api/v1',
  );
}
