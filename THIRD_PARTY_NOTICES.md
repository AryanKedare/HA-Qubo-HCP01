# Third-party notices

The integration uses `qubopy==0.3.6` as a separately installed dependency. Its code is not vendored in this integration. The following notice is retained for attribution.

Source: https://github.com/selvakk2k/qubopy

```text
MIT License

Copyright (c) 2026 Selva Kumaran K

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

Home Assistant is separately installed and is licensed under Apache-2.0. No implementation code from the unlicensed camera integration repositories reviewed during research was copied.

The evidence records describe user-supplied APKs; the APKs and native binaries are not included in this bundle.

Live detections also use separately installed `paho-mqtt==2.1.0`, the Eclipse Paho Python MQTT client. Its source and license notices are maintained at https://github.com/eclipse-paho/paho.mqtt.python. No Paho implementation is vendored in this bundle.

The optional relay adapter uses separately installed `go2rtc-client>=0.4.0`, tested at 0.4.0 and licensed under Apache-2.0. Source and license: https://github.com/home-assistant-libs/python-go2rtc-client/tree/0.4.0. The minimum-version requirement lets Home Assistant select its compatible core dependency. No client implementation is vendored. A separately managed go2rtc server is optional and is not included in this integration.

The `ayushpsc/qubo-local-console` repository was consulted for its documented relay boundary. Its implementation was not copied or redistributed; it does not establish a working HCP01 backchannel on HA OS.
