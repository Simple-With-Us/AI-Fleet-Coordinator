import Foundation

// Every JSON block below is copied byte for byte from the spec's section 16
// (server-route-spec.md, version 5.5): the trust lists, the bad lists and the
// signed answers. Raw strings keep the printed formatting; the strict parser
// accepts any formatting that parses.

enum TrustListVectors {
    /// entry SHA-256 0110cd45b99ad0ac33ae668c2f0e2bef60c5c82e677dd53b697c95d3313c7af0
    public static let v1 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      }
    ],
    "issuedAt": "2026-11-07T20:00:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": null,
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 1
  },
  "countersignatures": [],
  "ownerSignature": "MEQCIEoIHgh5tSTYaS0VmQK23YZB80t_8iCa2eeQXXNNoMSvAiBDN7gpqShrSE1rKRDffXhzpr6m-ogmVX9Ua-ZGyGXuWQ"
}
"""#

    /// entry SHA-256 87d086a0aafbddecca8c85e87c3ec2acf6c953604195dfb8974c8653b644f11c
    public static let v2 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      },
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEuupAUkUqXTeWrCnK_xO-dZ-76OtdQ8e6ftZNWdPKGnllCdHfNA3pwHxj7I84TnMKeBWEGpILKbT_pJMyOr3urg",
        "deviceId": "d-629e62343180ad883d8f7a47",
        "name": "Test iPad B",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE_bA9-74nJfUWF1TD3uDhUMf_aVzkanRJaNlEVktoBFLNh8q5pVQGt60EPbZxxPKws9ZEa324ck7CIuKTOXKbMA",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAES3Gma5eyi9qXqF_Vm1wmgoCzO--_JXrGwLucGoRP8rz_pSI_p_W-AOULR1jsYIbIgRASoNX96Y1swYGCB12cpQ",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVWOuw9sD6n17pCEXE7zqP_HsA7Unt3pigQFwB-BvnKq93d2MT8XODx-KN05M36ZZiyIDAlhHSWqmKp7XmrZMXw"
      }
    ],
    "issuedAt": "2026-11-07T20:10:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 2
  },
  "countersignatures": [
    {
      "deviceId": "d-ae9428d695e414bcefc0ef5b",
      "signature": "MEQCIDYTYV54V_tX9CKZhk9P7RG6H0eKLKEnZiq0o5SfQuuCAiAHP9hX8KctsDEFpKTknVzrWngPo_CawkTJHlVPXc06Xw"
    }
  ],
  "ownerSignature": "MEYCIQCFuKCTZ523TAkne09GVbLaFQbQwlDfVzbpRo2vpzRxBgIhAMczoI9kkV8YAyeBqh90KIEP6w2CVjs62H700g6iP-HR"
}
"""#

    /// entry SHA-256 92ed746bbc595f8b45e5d8f44398fcfba052e9d49dd3ee8b6a706e37c6e86966
    public static let v3 = #"""
{
  "body": {
    "closed": true,
    "contract": "muster-trust-list/1",
    "devices": [],
    "issuedAt": "2026-11-07T20:20:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "c2b6d904493faab638728e46b4e43adf939825611f70e3190671af90ee511024",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 3
  },
  "countersignatures": [],
  "ownerSignature": "MEUCIQC4Cy7X1oppCMJBikG3expZKgokyrOVI6hjE158dIySXgIgaV_WSIz7tYYFLW38niZwFoSU2x2hf4rVKkjgIebLHDA"
}
"""#

    /// entry SHA-256 31c2a7574fa5821520b2cdea5894ad056518be43c98b19fb208f8e4d8ae529d4
    public static let v4 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETH7k5HURk_7DG-eMy6GVf66aD_dyBNIDRLa3uTE8mP92HxEXdfjyCUxsXHR34I0zbGhv7AWgXnX6fPjnCPKg6w",
        "deviceId": "d-f4e396a67ceefe6a551abbc0",
        "name": "Test Phone C",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEH-LOtR0pZ4orjdPxCYFfcdDQE-d2eXu_PdcNi1LBbnoqwMECfkwCwmFjjwClFRIBG0HSthRfgZDrEA_lasDHcg",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAED0rgDuFHSq-VF_k0617gyxsiHFtUDxsfckW3O1JTVER4MvMB_Ua3isHPgsjowUyL8_2wOhTroMi4mHR3bY_2tg",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEKCWVuPOr3TdZSendYJNllk98wOyLQ95mAdO7y4Hwqm5ZV-T4ISvA2sZy_tfact4OYzDc0pYxciaedztE5EKi8Q"
      }
    ],
    "issuedAt": "2026-11-07T20:50:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "5e06787afce950d2f803ac3716dc9ee0d033798f2803eb3393b6b3fa53e88ce8",
    "reopenTag": "98e5f483cf1d368013391fb0437be628a7105d78712382ddb9be9b4c82c9c8e9",
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 4
  },
  "countersignatures": [
    {
      "deviceId": "d-f4e396a67ceefe6a551abbc0",
      "signature": "MEQCIDB2JPuz7Pln2qYoYDN1KF4fELrTiirU5znbhd0d_cGKAiAy9McQ8yq6ntfFiBLWkXEFkyC1gF0np873UruEEDIKLw"
    }
  ],
  "ownerSignature": "MEUCIQDR0Lv-HcSFsAsR-39-qSn8MjL3mizHd8ltR8cy8LfP9wIgO2tuOksY4ScwjQLkFEZ88hCvzU9-tefjShWWEJUzP5Q"
}
"""#

    /// entry SHA-256 a59115d174c2b006b2d5fa6b529140516fd474da6afc73c5e2b4eb8bb99d1e98
    public static let v4b = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETH7k5HURk_7DG-eMy6GVf66aD_dyBNIDRLa3uTE8mP92HxEXdfjyCUxsXHR34I0zbGhv7AWgXnX6fPjnCPKg6w",
        "deviceId": "d-f4e396a67ceefe6a551abbc0",
        "name": "Test Phone C",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEH-LOtR0pZ4orjdPxCYFfcdDQE-d2eXu_PdcNi1LBbnoqwMECfkwCwmFjjwClFRIBG0HSthRfgZDrEA_lasDHcg",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAED0rgDuFHSq-VF_k0617gyxsiHFtUDxsfckW3O1JTVER4MvMB_Ua3isHPgsjowUyL8_2wOhTroMi4mHR3bY_2tg",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEKCWVuPOr3TdZSendYJNllk98wOyLQ95mAdO7y4Hwqm5ZV-T4ISvA2sZy_tfact4OYzDc0pYxciaedztE5EKi8Q"
      }
    ],
    "issuedAt": "2026-11-07T20:55:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "5e06787afce950d2f803ac3716dc9ee0d033798f2803eb3393b6b3fa53e88ce8",
    "reopenTag": "b199d430607e77d3e6a4ab354cf1a52a4faec626b2b994bb200c22d68fb5e1b0",
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 4
  },
  "countersignatures": [
    {
      "deviceId": "d-f4e396a67ceefe6a551abbc0",
      "signature": "MEUCIQDeWNKle0weRXipGwQTz8Q152R6UrqV6OM46oqejENyPwIgdF0IoYKJMOWLGzCc_yIvZSyjsVTRDoZTgOerNRbcfT0"
    }
  ],
  "ownerSignature": "MEUCIAFrdPeP4rX7Z4ThaoiyzZWFdZW1FWTmIHPY-vOPH1LzAiEAjt-3ef-sLqAHMWgP_KhdfsuO7DfyompJJa6qr8ytbeA"
}
"""#

}

enum BadListVectors {
    /// entry SHA-256 1bd580e86a50cc2c8da11ec23d0ee7580a3c55624fdc9788a839ce4d2894bd1a
    public static let t6 = #"""
{
  "body": {
    "closed": true,
    "contract": "muster-trust-list/1",
    "devices": [],
    "issuedAt": "2026-11-07T20:10:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAESUQZoy7P6Eua62UCeJvTZF7LzCX2Jb4L9NN_raKYT6_yDrRqx-ud2pf-Ogw66b1Dsj8-Hfcb82GN-8sUCuqhHw",
      "serverPublisher": null
    },
    "version": 2
  },
  "countersignatures": [],
  "ownerSignature": "MEUCICW2-FeDJ-0Ue0wZxH_ZZQI7L6n7P9EBBei2vHpky9aFAiEAhmEBazsuNAGcyyowY2y6iKRhoCPAThUwwiwfycF5UlI"
}
"""#

    /// entry SHA-256 540040efe15dcefb0c5f1d31749bafd66c22475e5630a327f4e817cdee5ececc
    public static let t7 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      },
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEuupAUkUqXTeWrCnK_xO-dZ-76OtdQ8e6ftZNWdPKGnllCdHfNA3pwHxj7I84TnMKeBWEGpILKbT_pJMyOr3urg",
        "deviceId": "d-629e62343180ad883d8f7a47",
        "name": "Test iPad B",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE_bA9-74nJfUWF1TD3uDhUMf_aVzkanRJaNlEVktoBFLNh8q5pVQGt60EPbZxxPKws9ZEa324ck7CIuKTOXKbMA",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAES3Gma5eyi9qXqF_Vm1wmgoCzO--_JXrGwLucGoRP8rz_pSI_p_W-AOULR1jsYIbIgRASoNX96Y1swYGCB12cpQ",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVWOuw9sD6n17pCEXE7zqP_HsA7Unt3pigQFwB-BvnKq93d2MT8XODx-KN05M36ZZiyIDAlhHSWqmKp7XmrZMXw"
      }
    ],
    "issuedAt": "2026-11-07T20:10:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "0000000000000000000000000000000000000000000000000000000000000000",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 2
  },
  "countersignatures": [
    {
      "deviceId": "d-ae9428d695e414bcefc0ef5b",
      "signature": "MEYCIQDmVC5PrE99Ih2d1s96ZkFcIEg07EP-jXGBuYGJ9nNxBwIhAKS0-hsnudSBFBzQL6r6OGrqljrQxEnf9_ZWUeYFyiSc"
    }
  ],
  "ownerSignature": "MEQCIGP6vYReSz9LDrop-FCOwedo9N8nsL2iBucXlzYBKLQIAiBLVa2gdZQrx-Q__XkOfrZ1WFSDgLWwCBCJJiwWUMUHcA"
}
"""#

    /// entry SHA-256 bdd8258defb64bf1be890c630356d20166d5c5248352cd7ee7b07358f15cdfb4
    public static let t8 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETH7k5HURk_7DG-eMy6GVf66aD_dyBNIDRLa3uTE8mP92HxEXdfjyCUxsXHR34I0zbGhv7AWgXnX6fPjnCPKg6w",
        "deviceId": "d-f4e396a67ceefe6a551abbc0",
        "name": "Test Phone C",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEH-LOtR0pZ4orjdPxCYFfcdDQE-d2eXu_PdcNi1LBbnoqwMECfkwCwmFjjwClFRIBG0HSthRfgZDrEA_lasDHcg",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAED0rgDuFHSq-VF_k0617gyxsiHFtUDxsfckW3O1JTVER4MvMB_Ua3isHPgsjowUyL8_2wOhTroMi4mHR3bY_2tg",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEKCWVuPOr3TdZSendYJNllk98wOyLQ95mAdO7y4Hwqm5ZV-T4ISvA2sZy_tfact4OYzDc0pYxciaedztE5EKi8Q"
      }
    ],
    "issuedAt": "2026-11-07T20:50:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "5e06787afce950d2f803ac3716dc9ee0d033798f2803eb3393b6b3fa53e88ce8",
    "reopenTag": "cf21cb1b1ae0a19198d139ae53228122f57996b742561545ad5dd49b3708c422",
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 4
  },
  "countersignatures": [
    {
      "deviceId": "d-f4e396a67ceefe6a551abbc0",
      "signature": "MEUCIQC-WFgJyZOzQXnTlGK5U92oXbe0ZBb-8ye19Gg9DyUMKwIgIqkRFWpQj02Huk3kwW4b6FquRS9YUluJtAZ61VBmqZY"
    }
  ],
  "ownerSignature": "MEQCIAvrD4BBNITvGdy2JfajuJtXVZsPnlIFXr9Lh1BX78e7AiAzi-24tJKko4Xj21x0UOYlAnl5lq4EoBunIKKob2cw6A"
}
"""#

    /// entry SHA-256 147f7c9202174d50a420ee636a1727ef552687e0445e7f4cb2ca8ccf238333d9
    public static let t10 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      }
    ],
    "issuedAt": "2026-11-07T20:20:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 3
  },
  "countersignatures": [
    {
      "deviceId": "d-ae9428d695e414bcefc0ef5b",
      "signature": "MEQCIEJt50Efc30icup-j8t-i2xwChCOfLYbSsLbMR_qwZSZAiA9zP4HMFZr__d1bqCRhoDby3WKluPeKiY12v6LFgtfdg"
    }
  ],
  "ownerSignature": "MEQCIDqGiyKA85gxRP7Me9X5c9L3IeA7L1TBcU4RfYxOT8sQAiAkN_Os0Li9TAlsyRPUW9L4KW2DBdORkIDKq33zV5tp8w"
}
"""#

    /// entry SHA-256 6d7968872364fd9c30c282339891b438efa80e61921d45cd752ae50a6107dafe
    public static let t11 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      },
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEuupAUkUqXTeWrCnK_xO-dZ-76OtdQ8e6ftZNWdPKGnllCdHfNA3pwHxj7I84TnMKeBWEGpILKbT_pJMyOr3urg",
        "deviceId": "d-629e62343180ad883d8f7a47",
        "name": "Test iPad B",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE_bA9-74nJfUWF1TD3uDhUMf_aVzkanRJaNlEVktoBFLNh8q5pVQGt60EPbZxxPKws9ZEa324ck7CIuKTOXKbMA",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAES3Gma5eyi9qXqF_Vm1wmgoCzO--_JXrGwLucGoRP8rz_pSI_p_W-AOULR1jsYIbIgRASoNX96Y1swYGCB12cpQ",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVWOuw9sD6n17pCEXE7zqP_HsA7Unt3pigQFwB-BvnKq93d2MT8XODx-KN05M36ZZiyIDAlhHSWqmKp7XmrZMXw"
      }
    ],
    "issuedAt": "2026-11-07T20:10:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEBeBfmdTfUbAQUH7Kn-LAXnK7MimR4Lg0OOCy8BI6RXyduxyJtlDpjqGgL6nSMQBY5bwmQsZ1g6QuSCxhz4I1aQ",
    "previousSHA256": "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 2
  },
  "countersignatures": [
    {
      "deviceId": "d-ae9428d695e414bcefc0ef5b",
      "signature": "MEUCIGxzEqBy4gcndxdhjkuLAVSQpCi8T9ID4CAdxSQm0Q00AiEAupl85-d5QVtC-0lYpKZdM14IS2jLJFdCc0B16LkzcZY"
    }
  ],
  "ownerSignature": "MEYCIQDOtMgPn1kEBih9TlIWxxZC53sxRDdYPp5xf2QjI-DzqQIhAJu9u0-PRzj80sTKBKLBVXBhoFT9KPTlEQFCdDyV3Rat"
}
"""#

    /// entry SHA-256 f0ad7a3756386268582e89869d27ed682f76794ec5707304bdd9a0e9ccbdec37
    public static let t12 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      },
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEuupAUkUqXTeWrCnK_xO-dZ-76OtdQ8e6ftZNWdPKGnllCdHfNA3pwHxj7I84TnMKeBWEGpILKbT_pJMyOr3urg",
        "deviceId": "d-629e62343180ad883d8f7a47",
        "name": "Test iPad B",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE_bA9-74nJfUWF1TD3uDhUMf_aVzkanRJaNlEVktoBFLNh8q5pVQGt60EPbZxxPKws9ZEa324ck7CIuKTOXKbMA",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAES3Gma5eyi9qXqF_Vm1wmgoCzO--_JXrGwLucGoRP8rz_pSI_p_W-AOULR1jsYIbIgRASoNX96Y1swYGCB12cpQ",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVWOuw9sD6n17pCEXE7zqP_HsA7Unt3pigQFwB-BvnKq93d2MT8XODx-KN05M36ZZiyIDAlhHSWqmKp7XmrZMXw"
      }
    ],
    "issuedAt": "2026-11-07T20:10:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 2
  },
  "countersignatures": [
    {
      "deviceId": "d-ae9428d695e414bcefc0ef5b",
      "signature": "MEQCIDYTYV54V_tX9CKZhk9P7RG6H0eKLKEnZiq0o5SfQuuCAiAHP9hX8KctsDEFpKTknVzrWngPo_CawkTJHlVPXc06Xw"
    }
  ],
  "ownerSignature": "MEUCIQDE30-GFX_rUidfw_YRShwgpye5ti6gQvTcoxxGsCpEAAIgA11DYHpzbNWNkK91ib5xaVrQ79aQR48eSxzsOsInupA"
}
"""#

    /// entry SHA-256 a5d38d2a96000d72ea68a93ca17cd093049b56ea6cc2fb0e43c635ee69afdb99
    public static let t13 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      },
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      }
    ],
    "issuedAt": "2026-11-07T20:10:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 2
  },
  "countersignatures": [
    {
      "deviceId": "d-ae9428d695e414bcefc0ef5b",
      "signature": "MEYCIQDntVslIpf3b9voKlUjtgjvYcrOKR4nz3Q0hBfiGdTcqAIhAMeLVebXlVFzbjl5QZo1zgpNaQaU7skfYZYTd1A9mj2A"
    }
  ],
  "ownerSignature": "MEYCIQCHOxw8AzIXmUSyDNpBC77Gc-xI5WHx0T_SicTeDKqlrgIhAKVHXGQYaW-RbuHH504Q-qmtxiHZuILvMjzBaDt9X-Ce"
}
"""#

    /// entry SHA-256 b1c7492e460872be0e86c18701be037509837552200f49c99f6c75167925f21c
    public static let t14 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      },
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEuupAUkUqXTeWrCnK_xO-dZ-76OtdQ8e6ftZNWdPKGnllCdHfNA3pwHxj7I84TnMKeBWEGpILKbT_pJMyOr3urg",
        "deviceId": "d-629e62343180ad883d8f7a47",
        "name": "Test iPad B",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE_bA9-74nJfUWF1TD3uDhUMf_aVzkanRJaNlEVktoBFLNh8q5pVQGt60EPbZxxPKws9ZEa324ck7CIuKTOXKbMA",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAES3Gma5eyi9qXqF_Vm1wmgoCzO--_JXrGwLucGoRP8rz_pSI_p_W-AOULR1jsYIbIgRASoNX96Y1swYGCB12cpQ",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVWOuw9sD6n17pCEXE7zqP_HsA7Unt3pigQFwB-BvnKq93d2MT8XODx-KN05M36ZZiyIDAlhHSWqmKp7XmrZMXw"
      }
    ],
    "issuedAt": "2026-11-07T20:10:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 2
  },
  "countersignatures": [
    {
      "deviceId": "d-629e62343180ad883d8f7a47",
      "signature": "MEQCIA822LZH4C8O1ZwblWQnBaD-XxFvo4DPnLDe43hdkJgQAiA308DQ9VxVtpnLP4IvEXTD_O9wv0CnlMJR-EIGbhZo9g"
    }
  ],
  "ownerSignature": "MEYCIQCFuKCTZ523TAkne09GVbLaFQbQwlDfVzbpRo2vpzRxBgIhAMczoI9kkV8YAyeBqh90KIEP6w2CVjs62H700g6iP-HR"
}
"""#

    /// entry SHA-256 8ae6c261f7a4867b2526e909152d2f9bef76094427d52b886fe63d67fb56c346
    public static let t15 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETH7k5HURk_7DG-eMy6GVf66aD_dyBNIDRLa3uTE8mP92HxEXdfjyCUxsXHR34I0zbGhv7AWgXnX6fPjnCPKg6w",
        "deviceId": "d-f4e396a67ceefe6a551abbc0",
        "name": "Test Phone C",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEH-LOtR0pZ4orjdPxCYFfcdDQE-d2eXu_PdcNi1LBbnoqwMECfkwCwmFjjwClFRIBG0HSthRfgZDrEA_lasDHcg",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAED0rgDuFHSq-VF_k0617gyxsiHFtUDxsfckW3O1JTVER4MvMB_Ua3isHPgsjowUyL8_2wOhTroMi4mHR3bY_2tg",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEKCWVuPOr3TdZSendYJNllk98wOyLQ95mAdO7y4Hwqm5ZV-T4ISvA2sZy_tfact4OYzDc0pYxciaedztE5EKi8Q"
      }
    ],
    "issuedAt": "2026-11-07T20:50:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "5e06787afce950d2f803ac3716dc9ee0d033798f2803eb3393b6b3fa53e88ce8",
    "reopenTag": "98e5f483cf1d368013391fb0437be628a7105d78712382ddb9be9b4c82c9c8e9",
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 4
  },
  "countersignatures": [
    {
      "deviceId": "d-ae9428d695e414bcefc0ef5b",
      "signature": "MEUCIE4y0Nw-usi5qjTr5LM5H1UD7wPsyjaEMQvvPeOAey9bAiEAwMlxVs09BAVXcFFsVq7OjkYsfbjW2YyW5i5vGTFlWhU"
    }
  ],
  "ownerSignature": "MEUCIQDR0Lv-HcSFsAsR-39-qSn8MjL3mizHd8ltR8cy8LfP9wIgO2tuOksY4ScwjQLkFEZ88hCvzU9-tefjShWWEJUzP5Q"
}
"""#

    /// entry SHA-256 226778184ab6965ca94604efd830d57d1d19d6f95e962c556d7a81610c01007b
    public static let t16 = #"""
{
  "body": {
    "closed": true,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      }
    ],
    "issuedAt": "2026-11-07T20:10:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 2
  },
  "countersignatures": [],
  "ownerSignature": "MEUCIQCl1yGFLOWgYjpoCS0TuuyP7jtQZErHuBUKqlfYAec8qwIgQWfSPmscPnhTWhKYi1Hez13vmlHGe8ATXDVjDlZomSI"
}
"""#

    /// entry SHA-256 df40f333ba7d7370128c2efaacb3c6acde8a9dd6af0d4390192eea3e41c8ec72
    public static let t17 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      }
    ],
    "issuedAt": "2026-11-07T20:00:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "0000000000000000000000000000000000000000000000000000000000000000",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 1
  },
  "countersignatures": [],
  "ownerSignature": "MEUCIQDABl1QK-EVORC8hjsoA5Gyeu4Kg7BdoA_yCxTKiQC7JwIgMSfNn3tcz63piNnI5lvUFCYRZdgEOszkWPWe4tsU018"
}
"""#

    /// entry SHA-256 379aa0e81dfd6cb33670acd57650e3684d71c9d26128f9f73748abd929010a55
    public static let t18 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETH7k5HURk_7DG-eMy6GVf66aD_dyBNIDRLa3uTE8mP92HxEXdfjyCUxsXHR34I0zbGhv7AWgXnX6fPjnCPKg6w",
        "deviceId": "d-f4e396a67ceefe6a551abbc0",
        "name": "Test Phone C",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEH-LOtR0pZ4orjdPxCYFfcdDQE-d2eXu_PdcNi1LBbnoqwMECfkwCwmFjjwClFRIBG0HSthRfgZDrEA_lasDHcg",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAED0rgDuFHSq-VF_k0617gyxsiHFtUDxsfckW3O1JTVER4MvMB_Ua3isHPgsjowUyL8_2wOhTroMi4mHR3bY_2tg",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEKCWVuPOr3TdZSendYJNllk98wOyLQ95mAdO7y4Hwqm5ZV-T4ISvA2sZy_tfact4OYzDc0pYxciaedztE5EKi8Q"
      }
    ],
    "issuedAt": "2026-11-07T20:50:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "5e06787afce950d2f803ac3716dc9ee0d033798f2803eb3393b6b3fa53e88ce8",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 4
  },
  "countersignatures": [
    {
      "deviceId": "d-f4e396a67ceefe6a551abbc0",
      "signature": "MEUCIQC1yKbBZ-jBIevame4bd36b27bBo4lPbEAF5wn5J7O3jQIgBcnw6YNncLx9iD86tOBLgG3prdUpkpzbfJo9qqg_lxA"
    }
  ],
  "ownerSignature": "MEUCIDIWWOpwHR_lf4OG5gb2MlYKKpk-U5VtxlCJiao8FAnAAiEAxTTd7M7sGnpwYhftRZfVlQ0dz6e7qzccMA-qOMM-bSE"
}
"""#

    /// entry SHA-256 9a6b4f41ab72f5d89cd2e6bb84f6fc1a6ee4e9f03214f461c28a018614865aeb
    public static let t19 = #"""
{
  "body": {
    "closed": true,
    "contract": "muster-trust-list/1",
    "devices": [],
    "issuedAt": "2026-11-07T20:10:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": null,
      "serverPublisher": null
    },
    "version": 2
  },
  "countersignatures": [],
  "ownerSignature": "MEUCIDVjSg_TZTl_CW15iPrsjqA4pMz1wETx3xpbovVDt1uFAiEAgQa-v_ourVZUoFFUHbr9VXV8u8mQIn8-jXbIr0K_oTA"
}
"""#

    /// entry SHA-256 78005061353b495f74ac02e2e422385945f6cb53886d6ccf253d3fa26215c536
    public static let t20 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEuupAUkUqXTeWrCnK_xO-dZ-76OtdQ8e6ftZNWdPKGnllCdHfNA3pwHxj7I84TnMKeBWEGpILKbT_pJMyOr3urg",
        "deviceId": "d-629e62343180ad883d8f7a47",
        "name": "Test iPad B",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE_bA9-74nJfUWF1TD3uDhUMf_aVzkanRJaNlEVktoBFLNh8q5pVQGt60EPbZxxPKws9ZEa324ck7CIuKTOXKbMA",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAES3Gma5eyi9qXqF_Vm1wmgoCzO--_JXrGwLucGoRP8rz_pSI_p_W-AOULR1jsYIbIgRASoNX96Y1swYGCB12cpQ",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVWOuw9sD6n17pCEXE7zqP_HsA7Unt3pigQFwB-BvnKq93d2MT8XODx-KN05M36ZZiyIDAlhHSWqmKp7XmrZMXw"
      }
    ],
    "issuedAt": "2026-11-07T20:50:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "5e06787afce950d2f803ac3716dc9ee0d033798f2803eb3393b6b3fa53e88ce8",
    "reopenTag": "368c3e1db040ba98f33cb202502b0961b3ba6288b715ceef789f361fa0d3800c",
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 4
  },
  "countersignatures": [
    {
      "deviceId": "d-629e62343180ad883d8f7a47",
      "signature": "MEQCIHOR4elOIfK3NP4PADHU9IY8gZiuzfSGZRLWPqsC9r1UAiBECgiS6uaf0KQp6sdQnNRjfflCbu5BUoJzxNhs8ftA6g"
    }
  ],
  "ownerSignature": "MEUCIQC4T3c8v712RIq-9BPip0IVX23xUS0VaCb2vBzs6sAjngIgDaKuK2UzR-55OPUC2asYYeLc4luv2ZJl4Dpu88Ya_Js"
}
"""#

    /// entry SHA-256 45a1fab26e0fa2efec35b9a7178cee6f6ab384ca46f0cb91afe716405990a5f5
    public static let t21 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETH7k5HURk_7DG-eMy6GVf66aD_dyBNIDRLa3uTE8mP92HxEXdfjyCUxsXHR34I0zbGhv7AWgXnX6fPjnCPKg6w",
        "deviceId": "d-f4e396a67ceefe6a551abbc0",
        "name": "Test Phone C",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEH-LOtR0pZ4orjdPxCYFfcdDQE-d2eXu_PdcNi1LBbnoqwMECfkwCwmFjjwClFRIBG0HSthRfgZDrEA_lasDHcg",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAED0rgDuFHSq-VF_k0617gyxsiHFtUDxsfckW3O1JTVER4MvMB_Ua3isHPgsjowUyL8_2wOhTroMi4mHR3bY_2tg",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEKCWVuPOr3TdZSendYJNllk98wOyLQ95mAdO7y4Hwqm5ZV-T4ISvA2sZy_tfact4OYzDc0pYxciaedztE5EKi8Q"
      }
    ],
    "issuedAt": "2026-11-07T20:50:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "5e06787afce950d2f803ac3716dc9ee0d033798f2803eb3393b6b3fa53e88ce8",
    "reopenTag": "9477dc539be54017c596289fc8859de13c6f1ab807958d3dad6413238fb97988",
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 4
  },
  "countersignatures": [
    {
      "deviceId": "d-f4e396a67ceefe6a551abbc0",
      "signature": "MEYCIQDnZIxoSIiTpEylaV6cA_fS8szQquS5LuXVPV1cfe1_7wIhAOWenYAoyLdN43eGgAePoAiT3lbvAyOs8-Yf2EOwDrOI"
    }
  ],
  "ownerSignature": "MEQCIBusjBYWAvZHntfKtH9kDWcOYroie-O2sdcWlnFvNCJhAiA--FEu69qrAVhKuE2UBrqotCXKi8SntkHIMwP946_mHw"
}
"""#

    /// entry SHA-256 2775f7a6f73bbae98c8cdfc182d45c539037a8c39f21dc6987da800e822a765f
    public static let t24 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      }
    ],
    "issuedAt": "2026-11-07T20:05:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": null,
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 1
  },
  "countersignatures": [],
  "ownerSignature": "MEUCIAaMIGeuZ34v74Ad1Jdx-0rSzk0h3l8N40hqHv-IyD1QAiEAtRe6el3FtB6GNrGtwZR6f_E4yjIQvku_tQx898C7uPw"
}
"""#

    /// entry SHA-256 d15cfdf2e9c45979b705ebd92baa98fd173acde35ce3bd23abcacbb4f6059b97
    public static let t25 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      },
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEuupAUkUqXTeWrCnK_xO-dZ-76OtdQ8e6ftZNWdPKGnllCdHfNA3pwHxj7I84TnMKeBWEGpILKbT_pJMyOr3urg",
        "deviceId": "d-629e62343180ad883d8f7a47",
        "name": "Test iPad B",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE_bA9-74nJfUWF1TD3uDhUMf_aVzkanRJaNlEVktoBFLNh8q5pVQGt60EPbZxxPKws9ZEa324ck7CIuKTOXKbMA",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAES3Gma5eyi9qXqF_Vm1wmgoCzO--_JXrGwLucGoRP8rz_pSI_p_W-AOULR1jsYIbIgRASoNX96Y1swYGCB12cpQ",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVWOuw9sD6n17pCEXE7zqP_HsA7Unt3pigQFwB-BvnKq93d2MT8XODx-KN05M36ZZiyIDAlhHSWqmKp7XmrZMXw"
      }
    ],
    "issuedAt": "2026-11-07T20:10:00Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": null,
      "serverPublisher": null
    },
    "version": 2
  },
  "countersignatures": [
    {
      "deviceId": "d-ae9428d695e414bcefc0ef5b",
      "signature": "MEUCIQCAlGFqQxrq1Rqbcu9naVLFqkBqLWJvOkdJryDj6UY43wIgNcGJmVax4q-shuNZZgiuSW7OwoF4xJ0vqsNO-rzbk-c"
    }
  ],
  "ownerSignature": "MEYCIQDMlQQ6pt2Irt3n6EUuA9v9GbyPNESSxP8pD9sWr0lOnwIhAMM1Sjf7LBmWIihdYS4HraOj9VCvQuTHiL5fG8FBUHKs"
}
"""#

    /// entry SHA-256 3d2ca57b5bce35eff4327f574fef48c7c8e09c86b44890dc3a334a3ac59620f6
    public static let t26 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      }
    ],
    "issuedAt": "2026-11-07T20:00:30Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": null,
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 1
  },
  "countersignatures": [],
  "ownerSignature": "MEUCIFxRVNQt6GBqHHkwEAGh_KWebrgR6Dwz8E45uOau4tzJAiEA21-xzkkpOZfV5fRofpVDL6_hjfrHOpbam3uhz0euF-x"
}
"""#

    /// entry SHA-256 4c949c1c28376e08ac0da53b64c0243ec8bcacb7eb0dad1abc3cca4a2f05de40
    public static let t27 = #"""
{
  "body": {
    "closed": false,
    "contract": "muster-trust-list/1",
    "devices": [
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEgLxT0run_JYlj2CY2lEYFAhCfGMoh-1Q2HxSODhM4j0boQdGe-OA9Sa_WOPmi0p15BDqD_ZxBkiKyYljQyj0Lg",
        "deviceId": "d-ae9428d695e414bcefc0ef5b",
        "name": "Test Phone A",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETc9UlPQaEGmS86h02BDlWsQALVfu2oYjQHRbDkyhxmec9zFNnpDTkWOX-Ki1D1Ty3BKQIAkVU6cp0FyJ5AsZYQ",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEa_YIgLInEJOjngBXp3gB4F6BWt_SAEZMeOU0yDY-uyRpmrHR7-5x2LLCAEZY6QpIq_VcytQlySQQAoy9y86sIw",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENKYBMrkHEF5vbsQDSgfcQUiD_12yOXThq2Nn06nVIeFabNxtAoJZBWoi4GSXcnf_CZ1eBGiAOp_GLzJJktVBUg"
      },
      {
        "approvalKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEuupAUkUqXTeWrCnK_xO-dZ-76OtdQ8e6ftZNWdPKGnllCdHfNA3pwHxj7I84TnMKeBWEGpILKbT_pJMyOr3urg",
        "deviceId": "d-629e62343180ad883d8f7a47",
        "name": "Test iPad B",
        "notificationKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE_bA9-74nJfUWF1TD3uDhUMf_aVzkanRJaNlEVktoBFLNh8q5pVQGt60EPbZxxPKws9ZEa324ck7CIuKTOXKbMA",
        "readingKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAES3Gma5eyi9qXqF_Vm1wmgoCzO--_JXrGwLucGoRP8rz_pSI_p_W-AOULR1jsYIbIgRASoNX96Y1swYGCB12cpQ",
        "requestKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVWOuw9sD6n17pCEXE7zqP_HsA7Unt3pigQFwB-BvnKq93d2MT8XODx-KN05M36ZZiyIDAlhHSWqmKp7XmrZMXw"
      }
    ],
    "issuedAt": "2026-11-07T20:10:30Z",
    "ownerKey": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEVzkkcfsegaoVRZFzkDIoVF5bEqxUarf9x8v30K8pWB_JGjq4wKAmg96uVQ704aEAZtLFNi_PbZfc69WlOvJovw",
    "previousSHA256": "0dfd951c5317bb228f6e95931175b59d3e0a206e08b5e4c2fed06070b7ff934e",
    "reopenTag": null,
    "services": {
      "macAgreement": null,
      "macExecutor": null,
      "macPublisher": null,
      "serverExecutor": null,
      "serverExecutorAgreement": null,
      "serverHelper": "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE7eq30mr1oP043ORJ4UfBGVRKXGDc655WHh8DvUh6Jdbp3jTGbZSbdaiTTFrK5bdAkMBRMt8uVfIQeyCAQv5OBg",
      "serverPublisher": null
    },
    "version": 2
  },
  "countersignatures": [
    {
      "deviceId": "d-ae9428d695e414bcefc0ef5b",
      "signature": "MEUCIFeXjyOC1-n_pzvParjh67PwT_xep1ZsomUtDfTJQ66VAiEA85jz4X_BjVyAtUHe4h8l9B7BYBkkfN3f5AzdAK0uIxt"
    }
  ],
  "ownerSignature": "MEQCIH5KB1VmjnUM6G72-J_Nm4kEsbTMcwi3IjPnPdcdjqAlAiBrg1WySrVksuwSNd_W5EPhCgoadnFKZmFw16ev7egGjQ"
}
"""#

}

enum SignedAnswerVectors {
    /// canonical body SHA-256 e5b96a09d1ced478758f712c44d03de5ab448b179615eee4574c745c72444d8c
    public static let planV1 = #"""
{
  "body": {
    "action": "restart",
    "claimed": {
      "deviceId": "d-ae9428d695e414bcefc0ef5b",
      "jobId": "job7k2m9q4x1",
      "jobNonce": "0f1e2d3c4b5a69788796a5b4c3d2e1f0"
    },
    "contract": "muster-signed-plan/1",
    "helperTrustListVersion": 1,
    "host": "server",
    "issuedAt": "2026-11-07T20:59:50Z",
    "plan": "{\"action\":\"restart\",\"auditTarget\":\"fleet-server-status.timer\",\"commands\":[[\"/usr/bin/systemctl\",\"--user\",\"restart\",\"fleet-server-status.timer\"]],\"contract\":\"fleet-ops-plan/1\",\"scope\":\"server\",\"target\":\"fleet-server-status.timer\"}",
    "planSHA256": "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d",
    "target": "fleet-server-status.timer"
  },
  "keyId": "38fbd10025f412d0",
  "kind": "plan",
  "protocol": "muster-helper/1",
  "signature": "MEQCIBI-WzxlGZY8xxVBbDfsF3MHFzjcQtzIuF8oDmr4gdIwAiAjElcSer1SSIzSYv4nfUINKMoEJcdiRUrWTF6DR3Hipg"
}
"""#

    /// canonical body SHA-256 fb00db21378ae4d8e6a8bf31a04d5d221ea1533f6461fdf4e08432187971a134
    public static let resultV1done = #"""
{
  "body": {
    "action": "restart",
    "approvalNonce": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "auditId": "a1b2c3d4",
    "contract": "muster-signed-result/1",
    "detail": "restarted",
    "deviceId": "d-ae9428d695e414bcefc0ef5b",
    "finishedAt": "2026-11-07T21:00:33Z",
    "helperTrustListVersion": 1,
    "host": "server",
    "jobId": "job7k2m9q4x1",
    "jobNonce": "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
    "outcome": "done",
    "outputB64": null,
    "planSHA256": "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d",
    "target": "fleet-server-status.timer"
  },
  "keyId": "38fbd10025f412d0",
  "kind": "result",
  "protocol": "muster-helper/1",
  "signature": "MEUCIQDFqIlO-vpC-wNdOSG5Ur01GaDAX4Dsx-rnrD4dPtbt5AIgCQNAsiX-Gogq0eugYSG74vfOHC-VsbzPPJrq7yCyXTw"
}
"""#

    /// canonical body SHA-256 f4a7c0ea905cc4bcfc14a5b8c783043f4e15dca1801fc87deeb573bad46564f1
    public static let refusalV3 = #"""
{
  "body": {
    "claimed": {
      "action": "restart",
      "approvalNonce": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
      "deviceId": "d-ae9428d695e414bcefc0ef5b",
      "host": "server",
      "jobId": "job7k2m9q4x1",
      "jobNonce": "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
      "planSHA256": "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d",
      "target": "fleet-server-status.timer"
    },
    "contract": "muster-signed-refusal/1",
    "errorCode": "bad_signature",
    "helperTrustListVersion": 1,
    "reason": null,
    "refusedAt": "2026-11-07T21:00:31Z",
    "verified": false
  },
  "keyId": "38fbd10025f412d0",
  "kind": "refusal",
  "protocol": "muster-helper/1",
  "signature": "MEUCIHAe62OgP73rmOwN7Ky9mjZBR1uwWXunD7OjUTDP1fkBAiEA2rNL6Vvp4fWWXms2xUSou9fmOGl1xjPkpHT6fSstli0"
}
"""#

    /// canonical body SHA-256 113a684901cfd1c87f6a7cd0585bcc3cb568ebb1fc668ee31e3e43fee036c067
    public static let refusalV6 = #"""
{
  "body": {
    "action": "restart",
    "approvalNonce": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "contract": "muster-signed-refusal/1",
    "deviceId": "d-ae9428d695e414bcefc0ef5b",
    "errorCode": "plan_mismatch",
    "helperTrustListVersion": 1,
    "host": "server",
    "jobId": "job7k2m9q4x1",
    "jobNonce": "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
    "planSHA256": "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d",
    "reason": null,
    "refusedAt": "2026-11-07T21:00:31Z",
    "target": "fleet-server-status.timer",
    "verified": true
  },
  "keyId": "38fbd10025f412d0",
  "kind": "refusal",
  "protocol": "muster-helper/1",
  "signature": "MEQCIB_8NHvQdv48xg8TgovOU637BcoC9lqMwR_kYuEYfdgnAiBV4XQMbyQdqc5Yv4mA14m58zWHOspy6MTf_aP1I6EE6w"
}
"""#

    /// canonical body SHA-256 b2d1e8effab6fdd11c54ab286de0e74543ae33f19812f2a7132c0631b6edca6d
    public static let chainRefusalT7 = #"""
{
  "body": {
    "chain": {
      "entrySHA256": "540040efe15dcefb0c5f1d31749bafd66c22475e5630a327f4e817cdee5ececc",
      "final": false,
      "version": 2
    },
    "contract": "muster-signed-refusal/1",
    "errorCode": "chain_refused",
    "helperTrustListVersion": 1,
    "reason": "previous_hash",
    "refusedAt": "2026-11-07T20:11:00Z",
    "verified": false
  },
  "keyId": "38fbd10025f412d0",
  "kind": "refusal",
  "protocol": "muster-helper/1",
  "signature": "MEUCIBeOMeZWVmAl0KKbKsOg5NFa11knxMAv2wgHs9jWvXIHAiEA4V8NGSNeUWv2i7EnvxnbqepllmVpOAiQzmyts4DOXzg"
}
"""#

    /// canonical body SHA-256 9d298b221e08f88f8f2579f7cd9d9576625e3866f561e15721ddc83fddc215dd
    public static let ackAfterT2 = #"""
{
  "body": {
    "at": "2026-11-07T20:12:02Z",
    "closed": false,
    "contract": "muster-signed-ack/1",
    "finalRefusals": [],
    "helperTrustListVersion": 2,
    "signedByCurrentKey": true,
    "trustListSHA256": "c2b6d904493faab638728e46b4e43adf939825611f70e3190671af90ee511024"
  },
  "keyId": "38fbd10025f412d0",
  "kind": "ack",
  "protocol": "muster-helper/1",
  "signature": "MEQCIFhV5Qz7or-RV1MPPcYCbJPOcjDNBLkFG9Upx3cklnWWAiAuc9m4lzy6f_xgbI8dHGLZlMr9bRngI3Rdx2A0xwPfCA"
}
"""#

    /// canonical body SHA-256 4980ff6b3ac2e8aba483bb620c9d497564a3906459c53f6e4a73fe614f1db543
    public static let ackAfterT3 = #"""
{
  "body": {
    "at": "2026-11-07T20:22:02Z",
    "closed": true,
    "contract": "muster-signed-ack/1",
    "finalRefusals": [],
    "helperTrustListVersion": 3,
    "signedByCurrentKey": true,
    "trustListSHA256": "5e06787afce950d2f803ac3716dc9ee0d033798f2803eb3393b6b3fa53e88ce8"
  },
  "keyId": "38fbd10025f412d0",
  "kind": "ack",
  "protocol": "muster-helper/1",
  "signature": "MEQCIBz42pls5KK5Y2NElye4f8_6lUYfGxJ6aWlyws0a_cNzAiAGyw3Y7S0mJmpVzpWJ2oUC-ITrsIVLTzmxdT_n6E2tFQ"
}
"""#

}

enum TrustVectorEntryHashes {
    static let v1 = "0110cd45b99ad0ac33ae668c2f0e2bef60c5c82e677dd53b697c95d3313c7af0"
    static let v2 = "87d086a0aafbddecca8c85e87c3ec2acf6c953604195dfb8974c8653b644f11c"
    static let v3 = "92ed746bbc595f8b45e5d8f44398fcfba052e9d49dd3ee8b6a706e37c6e86966"
    static let v4 = "31c2a7574fa5821520b2cdea5894ad056518be43c98b19fb208f8e4d8ae529d4"
    static let v4b = "a59115d174c2b006b2d5fa6b529140516fd474da6afc73c5e2b4eb8bb99d1e98"
    static let t6 = "1bd580e86a50cc2c8da11ec23d0ee7580a3c55624fdc9788a839ce4d2894bd1a"
    static let t7 = "540040efe15dcefb0c5f1d31749bafd66c22475e5630a327f4e817cdee5ececc"
    static let t8 = "bdd8258defb64bf1be890c630356d20166d5c5248352cd7ee7b07358f15cdfb4"
    static let t10 = "147f7c9202174d50a420ee636a1727ef552687e0445e7f4cb2ca8ccf238333d9"
    static let t11 = "6d7968872364fd9c30c282339891b438efa80e61921d45cd752ae50a6107dafe"
    static let t12 = "f0ad7a3756386268582e89869d27ed682f76794ec5707304bdd9a0e9ccbdec37"
    static let t13 = "a5d38d2a96000d72ea68a93ca17cd093049b56ea6cc2fb0e43c635ee69afdb99"
    static let t14 = "b1c7492e460872be0e86c18701be037509837552200f49c99f6c75167925f21c"
    static let t15 = "8ae6c261f7a4867b2526e909152d2f9bef76094427d52b886fe63d67fb56c346"
    static let t16 = "226778184ab6965ca94604efd830d57d1d19d6f95e962c556d7a81610c01007b"
    static let t17 = "df40f333ba7d7370128c2efaacb3c6acde8a9dd6af0d4390192eea3e41c8ec72"
    static let t18 = "379aa0e81dfd6cb33670acd57650e3684d71c9d26128f9f73748abd929010a55"
    static let t19 = "9a6b4f41ab72f5d89cd2e6bb84f6fc1a6ee4e9f03214f461c28a018614865aeb"
    static let t20 = "78005061353b495f74ac02e2e422385945f6cb53886d6ccf253d3fa26215c536"
    static let t21 = "45a1fab26e0fa2efec35b9a7178cee6f6ab384ca46f0cb91afe716405990a5f5"
    static let t24 = "2775f7a6f73bbae98c8cdfc182d45c539037a8c39f21dc6987da800e822a765f"
    static let t25 = "d15cfdf2e9c45979b705ebd92baa98fd173acde35ce3bd23abcacbb4f6059b97"
    static let t26 = "3d2ca57b5bce35eff4327f574fef48c7c8e09c86b44890dc3a334a3ac59620f6"
    static let t27 = "4c949c1c28376e08ac0da53b64c0243ec8bcacb7eb0dad1abc3cca4a2f05de40"
}

enum SignedAnswerBodyHashes {
    static let planV1 = "e5b96a09d1ced478758f712c44d03de5ab448b179615eee4574c745c72444d8c"
    static let resultV1done = "fb00db21378ae4d8e6a8bf31a04d5d221ea1533f6461fdf4e08432187971a134"
    static let refusalV3 = "f4a7c0ea905cc4bcfc14a5b8c783043f4e15dca1801fc87deeb573bad46564f1"
    static let refusalV6 = "113a684901cfd1c87f6a7cd0585bcc3cb568ebb1fc668ee31e3e43fee036c067"
    static let chainRefusalT7 = "b2d1e8effab6fdd11c54ab286de0e74543ae33f19812f2a7132c0631b6edca6d"
    static let ackAfterT2 = "9d298b221e08f88f8f2579f7cd9d9576625e3866f561e15721ddc83fddc215dd"
    static let ackAfterT3 = "4980ff6b3ac2e8aba483bb620c9d497564a3906459c53f6e4a73fe614f1db543"
}
