# Testing with the fake mixer

`aiostudiolive.testing.FakeMixer` is an in-process console simulator. It answers Subscribe with a state tree, echoes writes to every client, mirrors linked aux pairs, sends `MS` fader echoes, and serves file lists. Downstream projects such as the Home Assistant integration use it in their tests.

```python
from aiostudiolive import StudioLiveClient
from aiostudiolive.testing import FakeMixer

mixer = FakeMixer()
await mixer.start()
client = StudioLiveClient("127.0.0.1", mixer.port)
await client.connect()
await mixer.apply("aux/ch3/volume", 0.25, exclude=None)   # simulate a change at the console
```

Tests against real hardware are marked `live` and skipped by default.
