// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "MusterKit",
    platforms: [.macOS(.v14), .iOS("18.0")],
    products: [.library(name: "MusterKit", targets: ["MusterKit"])],
    targets: [
        .target(name: "MusterKit"),
        .testTarget(name: "MusterKitTests", dependencies: ["MusterKit"]),
    ]
)
