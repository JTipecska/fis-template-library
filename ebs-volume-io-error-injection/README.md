# AWS Fault Injection Service Experiment: EBS Volume I/O Error Injection

This is an experiment template for use with AWS Fault Injection Service (FIS) and fis-template-library-tooling. This experiment template requires deployment into your AWS account and requires resources in your AWS account to inject faults into.

THIS TEMPLATE WILL INJECT REAL FAULTS! THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT
HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE

## Description

This experiment makes an Amazon EBS volume return real storage errors to the instance that writes to it. It works on single-AZ volumes and on [EBS Multi-AZ volumes](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-multi-az-volumes.html), and it is intended for applications that keep their own data on EBS and fail over when writes fail, such as self-managed databases and write-ahead logs.

The native FIS actions for EBS (`aws:ebs:pause-volume-io` and `aws:ebs:volume-io-latency`) hold or delay I/O without returning an error, and they do not support Multi-AZ volumes. This experiment covers the other case: writes that fail with an error. Both faults are applied to the volume through the Amazon EC2 API, so the errors come from EBS and not from a tool inside the instance.

| FaultType | What it does | Volumes | Errors the writer receives (measured, see [Observed behavior](#observed-behavior)) |
| --- | --- | --- | --- |
| `volume-detach` | Force-detaches the volume from the instance that writes to it, holds, then reattaches it | Single-AZ and Multi-AZ | `EIO` |
| `volume-failover` | Calls `FailoverVolumes`, which leaves the previous writer on the standby replica, holds, then fails back | Multi-AZ only | `EREMOTEIO`, then `EROFS` (ext4 with `errors=remount-ro`) or `EIO` (XFS) |

The two native actions and this experiment answer different questions: this experiment returns errors, and the native actions produce stalls and latency. To test a write stall without an error on single-AZ volumes, use [`ebs-volume-pause-io`](../ebs-volume-pause-io/README.md). To test slow I/O, use [`ebs-volume-io-latency`](../ebs-volume-io-latency/README.md). Both select all tagged volumes in one Availability Zone.

## Hypothesis

When the EBS volume that holds {data} for {service} returns I/O errors to the writer instance, the application detects the failed writes within {x} seconds, fails over to {standby} within {y} seconds, and loses no acknowledged write. After the fault ends, the previous writer cannot write to the volume until an operator or automation brings it back into service.

### What does this enable me to verify?

* Which error codes your application receives from a failing volume on your operating system, file system and mount options
* That your write health check detects failed writes and does not depend on one specific error code
* That your failover automation works when the volume is lost (`volume-detach`), including calling `FailoverVolumes` for a Multi-AZ volume and starting on the standby instance
* That the previous writer is fenced after a Multi-AZ failover (`volume-failover`)
* That your recovery runbook (unmount, file system check, mount, restart) returns the instance to service

## Prerequisites

Before running this experiment, ensure that:

1. You have the necessary permissions to execute the FIS experiment and to create the IAM roles and the Systems Manager document listed under [Create Required Experiment Resources](#create-required-experiment-resources).
2. The IAM role specified in the `roleArn` field has the required permissions to start the Systems Manager automation (sample policy provided).
3. The EBS volume you want to target has the `FIS-Ready=True` tag. The instances the volume is attached to must have the same tag, because the sample IAM policy only allows the fault on tagged volumes and tagged instances.
4. For Multi-AZ volumes, the Region supports them. [EBS Multi-AZ volumes](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-multi-az-volumes.html) are not available in US West (N. California), Middle East (Bahrain), Middle East (UAE), the AWS GovCloud (US) Regions and the China Regions. `volume-detach` still works for single-AZ volumes in those Regions.
5. The volume is a data volume attached to a running Linux instance. Root volumes are rejected. A Multi-AZ volume may also be attached to an instance in the standby Availability Zone.
6. To use the optional write probe, the instance that writes to the volume is a Linux instance managed by AWS Systems Manager (SSM Agent running, instance profile with `AmazonSSMManagedInstanceCore`) and has `python3` installed. Without the probe, the experiment runs no command on the instance.
7. For `volume-failover`, the volume is a Multi-AZ volume and its `FailoverReadiness` is `ready`.
8. You run the experiment against a non-production volume first. A forced detach does not give the instance the opportunity to flush file system caches, and the Amazon EC2 API reference states that it can lead to data loss or a corrupted file system.

### Create Required Experiment Resources

1. **IAM roles**: Create the following IAM roles in your account:
   - FIS execution role (`EbsVolumeIoErrorInjection-FIS-Role`) with the trust policy `fis-iam-trust-relationship.json` and the policy `ebs-volume-io-error-injection-fis-role-iam-policy.json`
   - Systems Manager automation role (`EbsVolumeIoErrorInjection-SSM-Automation-Role`) with the trust policy `ssm-iam-trust-relationship.json` and the policy `ebs-volume-io-error-injection-ssm-automation-role-iam-policy.json`

   Replace `<YOUR REGION>` and `<YOUR AWS ACCOUNT>` in both policies.

2. **Systems Manager document**: Create an Automation document named `EbsVolumeIoErrorInjection-Automation` from `ebs-volume-io-error-injection-automation.yaml`:

   ```bash
   aws ssm create-document \
     --name EbsVolumeIoErrorInjection-Automation \
     --document-type Automation \
     --document-format YAML \
     --content file://ebs-volume-io-error-injection-automation.yaml
   ```

3. **Experiment template**: Import `ebs-volume-io-error-injection-template.json` as described under [Import Experiment](#import-experiment).

## Parameters

Set these in the `documentParameters` of the `InjectVolumeFault` action in the experiment template. There is no FIS target in the template, because the volume is selected by `VolumeId`. Do not change the `targets` section.

| Parameter | Default | Description |
| --- | --- | --- |
| `VolumeId` | none | ID of the EBS volume to inject the fault into |
| `FaultType` | `volume-detach` | `volume-detach` or `volume-failover` |
| `DurationSeconds` | `120` | How long the fault is held before the volume is restored (10 to 3600) |
| `RestoreAfter` | `true` | `true` reattaches the volume or fails it back after the duration. Set it to `false` when your own automation takes over the volume during the experiment |
| `MountPoint` | empty | Mount point of the volume on the writer instance. When set, the write probe runs and its results are returned. When empty, the probe steps are skipped and no command runs on the instance |
| `RemountAfter` | `false` | `true` runs the optional recovery check after the probe results are collected, see [Recovery check](#recovery-check). Needs `MountPoint` |
| `ProbeIntervalMs` | `200` | Interval between probe writes |
| `ProbeDeadlineMs` | `1000` | A probe write that has not completed after this time is logged as a stall |

Example for a Multi-AZ failover with the write probe:

```json
{"VolumeId":"vol-0123456789abcdef0","FaultType":"volume-failover","DurationSeconds":"120","RestoreAfter":"true","MountPoint":"/data","RemountAfter":"false","ProbeIntervalMs":"200","ProbeDeadlineMs":"1000"}
```

## How it works

The experiment has one action, `aws:ssm:start-automation-execution`, which runs the Automation document. FIS target resolution is not used, so the experiment is not affected by the fact that FIS cannot resolve Multi-AZ volumes as targets.

1. **ValidateTarget** reads the volume and stops before any fault if the volume is not tagged `FIS-Ready=True`, is a root volume, or is not attached to exactly one running instance in its active Availability Zone. That instance is the writer. For `volume-failover` it also checks that the volume is Multi-AZ and ready to fail over.
2. **StartProbe** (skipped when `MountPoint` is empty) checks that the mount point is on the target volume and starts a probe on the writer. The probe writes a small file and calls `fsync` every `ProbeIntervalMs`, and logs the result, the error code and the latency of every write to `/var/log/fis-ebs-io-error-probe.log`.
3. **InjectFault** calls `DetachVolume` with `Force` for the writer's attachment, or `FailoverVolumes` for the volume, and waits until Amazon EC2 reports the change.
4. **HoldFault** waits for `DurationSeconds`. Your detection and failover automation is expected to act during this time.
5. **RestoreVolume** reattaches the volume to the writer with the original device name, or fails the volume back to the original Availability Zone. If the active Availability Zone changed during the experiment because your automation failed the volume over, the step leaves the volume where it is and reports that. This step also runs when the experiment is stopped or when the fault injection fails.
6. **CollectProbeResults** (skipped when `MountPoint` is empty) stops the probe and returns a summary: result counts, the last successful write, the first failures, the mount state and the related kernel messages.

7. **ValidateRecovery** (optional, only when `RemountAfter` is `true`) runs after the probe results are collected. See [Recovery check](#recovery-check).

Without `RemountAfter`, the runbook does not unmount, check or mount the file system. See [Restoring the file system](#restoring-the-file-system).

The Multi-AZ volume APIs are newer than the AWS SDK available in the Automation runtime, so the scripts in the document call the Amazon EC2 Query API directly with Signature Version 4 for `DescribeVolumes`, `DescribeVolumeStatus` and `FailoverVolumes`.

## Observed behavior

Measured in December 2026 in us-east-1 on `r8g.medium` instances with Amazon Linux 2023 (kernel 6.18), encrypted `gp3` volumes and the default NVMe I/O timeout, with the write probe at a 200 ms interval. Your results depend on your kernel, file system and mount options, so run the probe in your own environment.

| FaultType | Volume | File system | Time from API call to first failed write | What the probe saw |
| --- | --- | --- | --- | --- |
| `volume-detach` | Single-AZ | ext4, `errors=remount-ro` | 0.6 to 0.7 s | `EIO` on every write. The file system was marked as shut down. No `EROFS` |
| `volume-detach` | Multi-AZ | ext4, `errors=remount-ro` | 0.6 to 0.7 s | `EIO` on every write. The volume stayed ready to fail over, and a later `FailoverVolumes` succeeded |
| `volume-detach` | Single-AZ | XFS | 0.6 s | `EIO` on every write. XFS shut down |
| `volume-failover` | Multi-AZ | ext4, `errors=remount-ro` | 1.3 to 1.4 s | `EREMOTEIO` for about 5 seconds, then `EROFS` after ext4 remounted read-only |
| `volume-failover` | Multi-AZ | XFS | 1.4 s | `EREMOTEIO` for 1 to 12 seconds, then `EIO` after XFS shut down |

Additional observations:

* Writes that are not synced do not show the fault at once. A buffered write without `fsync` kept returning success for 5 to 12 seconds after the fault, until the file system went read-only or shut down. Writes with `fsync`, `fdatasync`, `O_DSYNC` or `O_DIRECT` failed on the first attempt. Use a synced write in your health check.
* No write stalled in any run. The probe logged no write that exceeded its 1,000 ms deadline, and failed writes returned their error within milliseconds.
* After a failover, the kernel on the previous writer logged `critical target error` with NVMe status `sc 0x82` for each rejected I/O. Reads from the standby attachment fail with `EREMOTEIO` as well.
* `DescribeVolumes` showed the Availability Zones swapped 1.4 to 2.5 seconds after the `FailoverVolumes` call. The instance in the new active Availability Zone mounted the volume and found the last acknowledged probe write.
* The forced detach completed within 2 seconds, and the device disappeared from the instance. After the reattach, the device appeared under a different NVMe device name.

These results describe the two faults in this experiment. They do not show how every real EBS impairment presents to an instance.

## Restoring the file system

After the experiment, the volume is attached and active again (unless `RestoreAfter` is `false` or your automation moved it), but the old mount on the writer instance is unusable. The device name on the instance can change after a reattach, so use the stable path under `/dev/disk/by-id/`.

For ext4:

```bash
umount /data
e2fsck -p /dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_vol0123456789abcdef0
mount /dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_vol0123456789abcdef0 /data
```

For XFS, unmount and mount again. The mount replays the log.

```bash
umount /data
mount /dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_vol0123456789abcdef0 /data
```

## Recovery check

The optional `ValidateRecovery` step reports whether the writer instance accepts a synced write again after the experiment. It runs only when `RemountAfter` is `true` and `MountPoint` is set, and it runs after the probe has stopped. On the writer instance it:

1. Waits up to 60 seconds for `/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_<volume ID without the hyphen>` to appear. If the device does not appear, the volume is not attached to this instance, for example because your automation moved the volume. The step then reports `recovered=skipped` and changes nothing.
2. Returns `recovered=true` without changing anything when the mount at `MountPoint` already accepts a synced write.
3. Otherwise unmounts `MountPoint`, runs `e2fsck -p` for ext2, ext3 and ext4 (an exit code of 4 or higher counts as a failure), or relies on the log replay at mount time for XFS, and mounts the volume again. It uses the `/etc/fstab` entry for `MountPoint` when there is one, and the device path otherwise.
4. Writes one block with `dd` using `oflag=dsync`, removes the test file, and prints `recovered=true elapsed_seconds=<n>` or `recovered=false reason="<reason>" elapsed_seconds=<n>`. The step fails when the result is `recovered=false`.

The result is in `ValidateRecovery.Output` of the automation execution. Use `RemountAfter` only when your own automation has not started the application on the writer instance, because the step unmounts the old mount. Other file systems are not supported and are reported as `recovered=false`. The step needs no additional IAM permission.

## Considerations

* `volume-failover` with `RestoreAfter=true` fails the volume back after the duration. If your automation started the application on the standby instance during the experiment, the fail back takes the volume away from it. Set `RestoreAfter` to `false` for that test and fail back yourself.
* After a failover, snapshots and AMIs can only be created from the instance in the new active Availability Zone. See the [EBS Multi-AZ volumes documentation](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-multi-az-volumes.html).
* Multi-Attach enabled volumes are rejected when more than one instance in the active Availability Zone is attached.
* The write probe supports Linux only. The experiment was tested with Linux instances.
* The probe writes one file named `.fis-ebs-io-error-probe` to the mount point and leaves it there.

## Stop Conditions

The template does not contain a CloudWatch alarm stop condition. It uses `{"source": "none"}`, so the experiment runs until it completes or until you stop it.

To add a CloudWatch alarm as a stop condition, replace the `stopConditions` entry in the template with the following, using the ARN of an alarm that you own:

```json
"stopConditions": [
    {
        "source": "aws:cloudwatch:alarm",
        "value": "arn:aws:cloudwatch:<YOUR REGION>:<YOUR AWS ACCOUNT>:alarm:<YOUR GUARD ALARM>"
    }
]
```

Choose an alarm on a metric that the fault does not move by itself, such as the error rate of a service that must stay healthy. An alarm on the write errors of the targeted writer stops the experiment at once, because the fault itself causes them. The FIS role needs `cloudwatch:DescribeAlarms`, which the sample policy contains. See [Stop conditions](https://docs.aws.amazon.com/fis/latest/userguide/stop-conditions.html).

FIS refuses to start an experiment when a stop condition alarm is not in the `OK` state, for example when it is in `ALARM` or `INSUFFICIENT_DATA`. Check the alarm state before you start the experiment:

```bash
aws cloudwatch describe-alarms --alarm-names <YOUR GUARD ALARM> --query 'MetricAlarms[].StateValue' --output text
```

Make sure that the alarm reports data, because an alarm that treats missing data as breaching stays out of the `OK` state.

When you stop the experiment during the fault, or when an alarm that you added stops it, FIS stops the Automation execution. The automation skips the remaining hold time and runs the restore and probe collection steps. Without a stop condition, the experiment runs until you stop it or until the automation has restored the volume and returned the probe results.

## Observability and stop conditions

Stop conditions are based on an AWS CloudWatch alarm based on an operational or 
business metric requiring an immediate end of the fault injection. This 
template makes no assumptions about your application and the relevant metrics 
and does not include stop conditions by default.

Signals to watch during the experiment:

* The probe summary in the output of the automation execution, and the full log in `/var/log/fis-ebs-io-error-probe.log` on the writer instance
* Your application's write error rate and write latency
* The `StatusCheckFailed_AttachedEBS` CloudWatch metric of the writer instance
* For Multi-AZ volumes, the `VolumeFailoverReadiness` and `VolumeReplicationDataState` CloudWatch metrics, the same fields in `DescribeVolumeStatus`, and the `EBS Failover Notification` event in Amazon EventBridge

## Next Steps
As you adapt this scenario to your needs, we recommend:
1. Reviewing the tag names you use to ensure they fit your specific use case.
2. Identifying business metrics tied to the application that writes to the volume.
3. Creating an Amazon CloudWatch metric and Amazon CloudWatch alarm to monitor the impact of the failed writes.
4. Adding a stop condition tied to the alarm to automatically halt the experiment if critical thresholds are breached.
5. Running both fault types with your own file system and mount options, and comparing the probe results with the error handling in your application.
6. Scoping the sample IAM policies to the specific volumes and instances you test.

## Import Experiment
You can import the json experiment template into your AWS account via cli or aws cdk. For step by step instructions on how, [click here](https://github.com/aws-samples/fis-template-library-tooling).
