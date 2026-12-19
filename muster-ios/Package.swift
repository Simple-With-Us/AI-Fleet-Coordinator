// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "MusterKit",
    platforms: [.macOS(.v14), .iOS("18.0")],
    products: [
        .library(name: "MusterKit", targets: ["MusterKit"]),
        .library(name: "MusterRemote", targets: ["MusterRemote"]),
    ],
    dependencies: [
        // Apple platforms use the system CryptoKit through canImport; this dependency
        // exists so the same sources build and test on Linux (`swift test` in Docker),
        // where the toolchain has no CryptoKit module.
        .package(url: "https://github.com/apple/swift-crypto.git", exact: "3.0.0"),
    ],
    targets: [
        .target(name: "MusterKit"),
        .target(name: "MusterRemote", dependencies: [.product(name: "Crypto", package: "swift-crypto")]),
        .testTarget(name: "MusterKitTests", dependencies: ["MusterKit"]),
        .testTarget(name: "MusterRemoteTests", dependencies: ["MusterRemote", "MusterKit"]),
    ]
)
