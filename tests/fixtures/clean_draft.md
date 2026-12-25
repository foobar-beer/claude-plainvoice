# How we cut the release build time

Last spring the release build took forty minutes, most of them spent in a test suite that ran every integration test twice.
We split the suite by package and ran the slow half on a separate runner, which brought the build down to eighteen minutes on the same hardware.

The second change was smaller. A cache key included the build timestamp, so every run missed the cache even when nothing had changed; fixing the key saved another four minutes.
