# Muster for iPhone and iPad

This is the iPhone and iPad companion.  It shows the same panels as the Mac app, in the same names, and it can plan and approve the same guarded actions against a fixture host.

It does not contact the Mac, the server, or the live fleet.  The live bridge, the hub, and real machine controls stay off until the owner decisions in `docs/muster-ios/design.md` are answered.  Release shows a disconnected phone and does not compile the fixture.  Debug shows a labeled fixture, a pairing code, and controls that change only that fixture.

The target lives outside `muster/` so this work does not trigger the signed Mac release.  `services.jays.Muster.ios.ci` is an unregistered simulator identifier, not a production App ID.  There is no TestFlight workflow in this target.

## What the phone can do

- Overview, The Mac, The Server, The Fleet, and Actions, including every Mac panel.
- Overview leads with a Needs Attention queue: every non-healthy reading across the panels, worst first, each labelled with its panel.  Each panel in a place list carries a badge with its own worst state when it is not healthy.
- Read-only rows for services, agents, the grid, drift, seat setup, server status, the Operator, resource limits, updates, apps and work, seats, controls, tools, processes, virtual machines, and bearers.
- Plan review for actions the design allows on the phone.  Stop and Redeploy need a second tap.  Face ID is required when the device has it.  A declined approval runs nothing.
- Mac-only actions stay visible and cannot run: Hog Hunter, knob writes, bearer rotation, compliance fixes, Test Wake, Clear History, and Operator settings.
- Fixture pairing compares the full host fingerprint with the code.  A wrong code is refused.

## Build

The workflow is `.github/workflows/muster-ios.yml`.  Locally, with Xcode and XcodeGen:

```sh
cd muster-ios
swift test
swift test -c release
xcodegen generate
xcodebuild -project MusterIOS.xcodeproj -scheme MusterIOS \
  -destination 'generic/platform=iOS Simulator' \
  CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO build
```
