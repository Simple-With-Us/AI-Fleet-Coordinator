// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "MusterKit",
    platforms: [.macOS(.v14), .iOS("18.0")],
    products: [
        .library(name: "MusterKit", targets: ["MusterKit"]),
        .library(name: "MusterRemote", targets: ["MusterRemote"]),
        .library(name: "MusterPairing", targets: ["MusterPairing"]),
    ],
    dependencies: [
        // Apple platforms use the system CryptoKit through canImport; this dependency
        // exists so the same sources build and test on Linux (`swift test` in Docker),
        // where the toolchain has no CryptoKit module.
        .package(url: "https://github.com/apple/swift-crypto.git", exact: "3.15.1"),
    ],
    targets: [
        .target(name: "MusterKit"),
        .target(name: "MusterRemote", dependencies: [
            .product(name: "Crypto", package: "swift-crypto", condition: .when(platforms: [.linux])),
        ]),
        // The pairing parser reads the payload MusterRemote defines, so the one strict
        // parser and the one fingerprint formatter stay the only implementations.  It
        // lives in its own target because MusterKit stays free of any in-package
        // dependency: the Xcode build of a local package cannot resolve one target
        // importing another that no linked product names.
        .target(name: "MusterPairing", dependencies: ["MusterKit", "MusterRemote"]),
        .testTarget(name: "MusterKitTests", dependencies: ["MusterKit"]),
        .testTarget(name: "MusterPairingTests", dependencies: ["MusterPairing"]),
        .testTarget(name: "MusterRemoteTests", dependencies: ["MusterRemote", "MusterKit"]),
    ]
)
