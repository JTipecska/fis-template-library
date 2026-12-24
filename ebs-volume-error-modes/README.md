# AWS Fault Injection Service Experiment: EBS Volume Error Modes for Self-Managed Databases

This is an experiment template for use with AWS Fault Injection Service (FIS) and fis-template-library-tooling. This experiment template requires deployment into your AWS account and requires resources in your AWS account to inject faults into.

THIS TEMPLATE WILL INJECT REAL FAULTS! THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT
HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE

## Description

This experiment makes the volume under a self-managed database misbehave while it stays attached, and reports what the operating system and the database did. It answers a different question than a failover test. A failover test removes the volume. This experiment keeps the volume in place and makes it return write errors, read errors, errors on every I/O, slow I/O or no answer at all, so that you can see whether your database and your health checks notice that the volume itself has a problem.

The fault is injected inside the instance, in the Linux device-mapper layer between the file system and the Amazon EBS device. The file system and the database receive the same error codes and delays that a failing block device produces. Amazon EBS is not changed: the volume, its replication and its failover readiness stay healthy during the experiment. The experiment works the same way for single-AZ volumes and for [EBS Multi-AZ volumes](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-multi-az-volumes.html), which the native FIS actions for EBS do not support.

| FaultMode | What the volume does | Device-mapper target |
| --- | --- | --- |
| `write-errors` | Every write and flush fails with an I/O error. Reads work | `flakey` with `error_writes` |
| `intermittent-write-errors` | Writes work for `IntermittentUpSeconds`, then fail for `IntermittentDownSeconds`, in a cycle | `flakey` with `error_writes` |
| `read-errors` | Every read from the device fails with an I/O error. Writes work | `flakey` with `error_reads` |
| `io-errors` | Every read and write fails with an I/O error | `error` |
| `latency` | Every read, write and flush is delayed by `LatencyMilliseconds` | `delay` |
| `stall` | I/O is accepted but not answered until the fault ends. No error is returned | suspended device |

Related experiments: [`ebs-volume-io-error-injection`](../ebs-volume-io-error-injection/README.md) removes or fails over the volume through the Amazon EC2 API. [`ebs-volume-pause-io`](../ebs-volume-pause-io/README.md) and [`ebs-volume-io-latency`](../ebs-volume-io-latency/README.md) use the native FIS actions on single-AZ volumes.

## Hypothesis

When the EBS volume that holds {database} starts to return {fault mode}, the database stops acknowledging writes within {x} seconds and does not acknowledge a write that it did not store. The health check marks the instance unhealthy within {y} seconds, and failover automation moves the workload within {z} seconds. After the volume works again, the database recovers with every acknowledged transaction present and passes its integrity check.

### What does this enable me to verify?

* That the database treats a failed write or a failed sync as fatal and does not retry the sync and continue
* That your health check detects each error mode, including the ones that return no error (`latency`, `stall`) and the one that leaves writes working (`read-errors`)
* What your clients receive in each mode: an error, a timeout or a slow answer
* That an intermittent volume fault does not leave the database in a state between healthy and failed
* Which recovery steps are needed after the volume works again (remount, crash recovery, restart), and how long they take
* That no acknowledged transaction is lost, using your own integrity check through `PostCheckScript`

## Prerequisites

Before running this experiment, ensure that:

1. You have the necessary permissions to execute the FIS experiment and to create the IAM role and the Systems Manager document listed under [Create Required Experiment Resources](#create-required-experiment-resources).
2. The IAM role specified in the `roleArn` field has the required permissions to send the Systems Manager command (sample policy provided).
3. The database instance has the `FIS-Ready=True` tag. The template selects all instances with this tag, so tag only the instances that you want to inject the fault into.
4. The instance is a Linux instance managed by AWS Systems Manager (SSM Agent running, instance profile with `AmazonSSMManagedInstanceCore`), with `dmsetup`, `systemd` and `flock` installed. All three are part of Amazon Linux 2023.
5. The kernel provides the device-mapper targets for the mode you use: `dm-flakey` for the three error modes that leave part of the I/O working, and `dm-delay` for `latency`. `read-errors` needs the `error_reads` feature of `dm-flakey`, which older kernels do not have (it was tested on Linux 6.18). The experiment stops before the fault when a module is missing, and restores the device when the kernel rejects the fault table.
6. The file system that holds the database files is on a device-mapper device with one linear segment on top of the EBS volume. This is the case for an LVM logical volume on one physical volume. For a file system directly on the EBS device, see [One-time setup](#one-time-setup). The root file system is not supported.
7. You run the experiment against a non-production database first. The fault makes the database fail or crash, and the file system can stay read-only or shut down after the experiment until it is mounted again.

### One-time setup

Device-mapper can only inject a fault into a device that it manages. If the file system is directly on the EBS device, put a linear mapping between them. The mapping passes every block through unchanged at offset 0, so the data on the volume is not modified and the volume can still be mounted without the mapping, for example on a standby instance after a Multi-AZ failover.

Stop the database, then run the following on the instance. Replace the volume ID and the mount point.

```bash
DEVICE=/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_vol0123456789abcdef0
umount /data
dmsetup create data-fis --table "0 $(blockdev --getsz $DEVICE) linear $DEVICE 0"
mount /dev/mapper/data-fis /data
```

Start the database again. The mapping lasts until the next reboot. To remove it earlier, stop the database, unmount the file system, run `dmsetup remove data-fis` and mount the EBS device directly.

With LVM no setup is needed, as long as the logical volume has one segment on one physical volume. `dmsetup table <vg>-<lv>` prints one line with the word `linear` in that case.

### Create Required Experiment Resources

1. **IAM role**: Create the FIS execution role (for example `EbsVolumeErrorModes-FIS-Role`) with the trust policy `fis-iam-trust-relationship.json` and the policy `ebs-volume-error-modes-iam-policy.json`. Replace `<YOUR REGION>` and `<YOUR AWS ACCOUNT>` in the policy.

2. **Systems Manager document**: Create a Command document named `EbsVolumeErrorModes` from `ebs-volume-error-modes-ssm-template.json`:

   ```bash
   aws ssm create-document \
     --name EbsVolumeErrorModes \
     --document-type Command \
     --document-format JSON \
     --content file://ebs-volume-error-modes-ssm-template.json
   ```

3. **Experiment template**: Import `ebs-volume-error-modes-template.json` as described under [Import Experiment](#import-experiment).

## Parameters

Set these in the `documentParameters` of the `InjectVolumeErrorMode` action in the experiment template.

| Parameter | Default | Description |
| --- | --- | --- |
| `MountPoint` | none | Mount point of the file system that holds the database files |
| `FaultMode` | `write-errors` | `write-errors`, `intermittent-write-errors`, `read-errors`, `io-errors`, `latency` or `stall` |
| `DurationSeconds` | `120` | How long the fault is held (1 to 3600) |
| `LatencyMilliseconds` | `200` | Only for `latency`. Delay added to every read, write and flush (1 to 60000) |
| `IntermittentUpSeconds` | `5` | Only for `intermittent-write-errors`. Seconds the volume works in each cycle. The cycle starts with this interval |
| `IntermittentDownSeconds` | `5` | Only for `intermittent-write-errors`. Seconds writes fail in each cycle |
| `PostCheckScript` | empty | Absolute path of an executable script on the instance. It runs as root after the volume is restored, with a limit of 10 minutes. A non-zero exit code fails the command |

Set the `duration` of the action to at least `DurationSeconds` plus the run time of your post-check plus one minute. FIS keeps the experiment running for the whole `duration`. In testing, when the command was still running at the end of the `duration`, FIS reported the experiment as completed without the result of the command. The template uses `PT5M` for a fault of 120 seconds.

## How it works

The experiment has one action, `aws:ssm:send-command`, which runs the Command document on every instance with the `FIS-Ready=True` tag. The document has three steps.

1. **ValidatePrerequisites** stops before any fault when `MountPoint` is not a mount point, is the root file system, is read-only or in an error state, is not on a single-segment linear device-mapper device, or is not backed by an EBS volume. It also stops when the kernel module for the mode is missing or when a previous run has not been restored. It writes a restore script and a watchdog script to `/var/lib/fis-ebs-volume-error-modes`.
2. **InjectFault** saves the current device-mapper table, starts the watchdog as a systemd unit, suspends the device, loads the table for the fault mode and resumes the device. For `stall` it leaves the device suspended. It then waits for `DurationSeconds` and loads the saved table again.
3. **RestoreAndCollect** restores the device if the previous step did not, and prints the fault times, the mount state, the result of one synced write to the file system, the kernel messages of the device-mapper device and the file system, and the number of error messages of the EBS device. It then runs `PostCheckScript` when one is set.

The watchdog runs outside the Systems Manager command. It restores the device when the command ends for any reason, for example when you stop the experiment, and no later than `DurationSeconds` plus 60 seconds after the fault step starts. In testing, a stopped experiment had the volume working again about one second after the stop request.

The experiment restores the device. It does not restore the file system or the database. After an error mode, the file system can be read-only or shut down and the database can be stopped, which is the state that your recovery procedure has to handle. The line `Synced write test after the restore` in the output tells you whether the file system accepts writes again.

### Post-check script

`PostCheckScript` is where you prove that the database is correct after the fault. A useful check does the recovery your runbook describes (mount the file system again when it is in an error state, start the database), waits for crash recovery, and then compares the transactions that your test workload saw acknowledged with the content of the database, and runs the integrity check of the database, such as `pg_amcheck` for PostgreSQL. Exit with a non-zero code when a transaction is missing or the check fails. FIS then reports the experiment as failed.

## Observed behavior

Measured in December 2026 in us-east-1 on an `r8g.medium` instance with Amazon Linux 2023 (kernel 6.18) and an encrypted `gp3` EBS Multi-AZ volume. PostgreSQL 16.16 with data checksums ran with its data directory and write-ahead log on the volume. A client inserted one row every 200 ms in its own transaction, with a client timeout of 15 seconds, and read a table every 2 seconds. The post-check mounted the file system again when needed, started PostgreSQL, compared the acknowledged inserts with the table and ran `pg_amcheck`. Each fault was held for 60 seconds through FIS (90 seconds for `intermittent-write-errors`). Your results depend on your database, kernel, file system and mount options.

| FaultMode | File system | What PostgreSQL and the client saw | State after the volume was restored |
| --- | --- | --- | --- |
| `write-errors` | ext4 | `PANIC: could not fdatasync file ... Input/output error` less than 0.1 s after the fault. The client received the error after 3.9 s and connection errors from then on. ext4 aborted its journal and went read-only 4 s after the fault, and PostgreSQL could not restart | File system read-only until mounted again. After the mount, crash recovery finished in less than 1 s |
| `intermittent-write-errors` (10 s up, 5 s down) | ext4 | Normal for the first 10 s. `PANIC` at the first failed write. The file system went read-only, so the database stayed down through the later intervals in which the volume worked | Same as `write-errors` |
| `read-errors` | ext4 | No effect while the data was in the page cache. After the page cache was dropped, new connections failed with `FATAL: could not open file ... Input/output error`. PostgreSQL did not crash, and ext4 stayed writable | Connections worked again at once. No recovery step |
| `io-errors` | ext4 | `PANIC` on the first write, then the server shut down because it could not read its data directory | File system read-only until mounted again, then crash recovery in less than 1 s |
| `latency` (200 ms) | ext4 | No error. Inserts took up to 427 ms instead of about 15 ms. A checkpoint took 5 s instead of 0.5 s | No recovery step |
| `latency` (2000 ms) | ext4 | No error. Inserts took up to 8.1 s. A checkpoint took 58 s | No recovery step |
| `stall` | ext4 | No error from the database. Inserts blocked, and the client timed out after 15 s. Reads of cached data worked. PostgreSQL logged nothing until the stall ended | Inserts continued at once. No recovery step |
| `write-errors` | XFS on LVM | A synced write returned `EIO` 0.06 s after the fault. XFS shut down within 2 s | File system shut down until mounted again |
| `stall` | XFS on LVM | A synced write blocked for the whole fault and then completed | No recovery step |

Additional observations:

* No acknowledged insert was missing in any run, and `pg_amcheck` reported no error. PostgreSQL stops with `PANIC` when a sync of the write-ahead log fails, which is the behavior to look for in your own database.
* The inserts that timed out on the client during `stall` were in the table afterwards. A client timeout does not mean that the transaction was not committed, so the client must handle an unknown outcome.
* In the error modes with ext4, the volume worked again at the end of the fault but the file system did not. A database that restarts by itself keeps failing until the file system is mounted again.
* `read-errors` showed no effect until the data had to be read from the device. To test it with a small database, drop the page cache during the fault (`echo 3 > /proc/sys/vm/drop_caches`).
* A synced write passes the delay more than once in the `latency` mode, because the data write and the flush are delayed separately. Compare the latency your database reports with your health check deadline and not with `LatencyMilliseconds`.
* The EBS Multi-AZ volume stayed `in-sync` and `ready` in every run, and the kernel logged no error for the EBS device. This confirms that the fault is above the EBS device.
* When the post-check returned a non-zero exit code, or the validation failed, FIS reported the experiment as `failed`. When the command was still running at the end of the action `duration`, FIS reported `completed`, so check the command output as well.

These results describe the faults in this experiment. They do not show how every real EBS impairment presents to an instance.

## Considerations

* The fault is guest-level. It reproduces what the operating system and the database see from a failing block device, and it does not change the volume in Amazon EBS. Amazon EBS status checks, volume events, CloudWatch volume metrics and Multi-AZ failover readiness do not react. To test the EBS side, use [`ebs-volume-io-error-injection`](../ebs-volume-io-error-injection/README.md).
* The experiment does not corrupt data, drop writes without an error or return wrong data. Those faults need a different tool and a database that is built to be checked for them.
* All instances with the `FIS-Ready=True` tag receive the fault at the same time. Do not tag the primary and its replicas together unless you want to test that.
* I/O that the file system has already handed to the device when the fault starts is not affected until the device is switched, which takes a few milliseconds.
* If the instance reboots during the fault, the device-mapper table is back to what the boot sequence creates, and the state directory `/var/lib/fis-ebs-volume-error-modes` still contains a `table` file. Remove that file before the next run.
* The document was tested with ext4 and XFS, with a plain linear mapping and with LVM. Devices with more than one segment, striped or mirrored logical volumes, and encrypted (`crypt`) devices are rejected by the validation.

## Stop Conditions

The template does not contain a CloudWatch alarm stop condition. It uses `{"source": "none"}`, so the experiment runs until the action `duration` ends or until you stop it.

To add a CloudWatch alarm as a stop condition, replace the `stopConditions` entry in the template with the following, using the ARN of an alarm that you own:

```json
"stopConditions": [
    {
        "source": "aws:cloudwatch:alarm",
        "value": "arn:aws:cloudwatch:<YOUR REGION>:<YOUR AWS ACCOUNT>:alarm:<YOUR GUARD ALARM>"
    }
]
```

Choose an alarm on a metric that the fault does not move by itself, such as the error rate of a service that must stay healthy. The FIS role then also needs `cloudwatch:DescribeAlarms`. See [Stop conditions](https://docs.aws.amazon.com/fis/latest/userguide/stop-conditions.html).

When you stop the experiment, or when an alarm stops it, FIS cancels the command and the watchdog on the instance restores the device. The `RestoreAndCollect` step and the post-check do not run in that case.

## Observability and stop conditions

Stop conditions are based on an AWS CloudWatch alarm based on an operational or 
business metric requiring an immediate end of the fault injection. This 
template makes no assumptions about your application and the relevant metrics 
and does not include stop conditions by default.

Signals to watch during the experiment:

* The output of the three steps of the command in Systems Manager Run Command
* The log of your database, and the error rate and latency your clients see
* The result of your health check, and the time it takes to change
* The kernel log on the instance (`journalctl -k`)

## Next Steps
As you adapt this scenario to your needs, we recommend:
1. Reviewing the tag names you use to ensure they fit your specific use case.
2. Identifying business metrics tied to the database.
3. Creating an Amazon CloudWatch metric and Amazon CloudWatch alarm to monitor the impact of the volume error mode.
4. Adding a stop condition tied to the alarm to automatically halt the experiment if critical thresholds are breached.
5. Running every fault mode with your own database, file system and mount options, with a post-check script that verifies the acknowledged transactions.
6. Scoping the sample IAM policy to the specific instances you test.

## Import Experiment
You can import the json experiment template into your AWS account via cli or aws cdk. For step by step instructions on how, [click here](https://github.com/aws-samples/fis-template-library-tooling).
