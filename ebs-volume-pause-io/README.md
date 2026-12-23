# AWS Fault Injection Service Experiment: EBS Pause Volume I/O

This is an experiment template for use with AWS Fault Injection Service (FIS) and fis-template-library-tooling. This experiment template requires deployment into your AWS account and requires resources in your AWS account to inject faults into.

THIS TEMPLATE WILL INJECT REAL FAULTS! THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT
HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE

## Description

This experiment pauses all I/O between the tagged Amazon EBS volumes in one Availability Zone and the instances they are attached to, using the native `aws:ebs:pause-volume-io` action. Reads and writes are held and return no error while the pause lasts. The template is generic. For the SAP specific variant see [`sap-ebs-pause-database-data`](../sap-ebs-pause-database-data/README.md).

The action does not make writes fail with an error. To test an application against failed writes, or to test EBS Multi-AZ volumes, use the [`ebs-volume-io-error-injection`](../ebs-volume-io-error-injection/README.md) experiment. To slow I/O down instead of stopping it, use [`ebs-volume-io-latency`](../ebs-volume-io-latency/README.md).

## Hypothesis

When I/O to the EBS volumes of {application} in {availability zone} is paused for {duration}, the application detects the stalled I/O within {x} seconds, serves requests from the other Availability Zones or fails over to {standby} within {y} seconds, and loses no acknowledged write. After the pause ends, the application returns to normal operation without manual action.

### What does this enable me to verify?

* That your monitoring detects stalled I/O (`VolumeStalledIOCheck`, `VolumeQueueLength`, volume status `impaired`)
* That your application or database fails over, or sheds the affected Availability Zone, when its volumes stall
* How your operating system timeout (`nvme_core.io_timeout`) shapes what the application sees, see [Pause duration and the NVMe I/O timeout](#pause-duration-and-the-nvme-io-timeout)
* That the application recovers when I/O resumes

## Prerequisites

Before running this experiment, ensure that:

1. You have the necessary permissions to execute the FIS experiment.
2. The IAM role specified in the `roleArn` field has the required permissions to pause volume I/O (sample policy `ebs-volume-pause-io-iam-policy.json`, trust policy `fis-iam-trust-relationship.json`).
3. The EBS volumes you want to target have the `FIS-Ready=True` tag and the `FIS-Application` tag. The instances the volumes are attached to must also have the `FIS-Ready=True` tag, because the sample IAM policy only allows `ec2:PauseVolumeIO` on tagged volumes and tagged instances.
4. All target volumes are in the same Availability Zone and are attached to instances built on the Nitro System. The volumes cannot be attached to instances on an Outpost.
5. The target volumes are single-AZ volumes. [EBS Multi-AZ volumes](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-multi-az-volumes.html) do not support AWS FIS.
6. You know the `nvme_core.io_timeout` value of the instances, see below.
7. You run the experiment against non-production volumes first.

## Targeting

The experiment selects volumes by tag and Availability Zone. All volumes that have the tags below and are in the Availability Zone you set are affected at the same time, so the template models an Availability Zone level storage impairment for the single-AZ volumes of an application.

| Target setting | Value in the template | What to change |
| --- | --- | --- |
| `resourceTags` `FIS-Ready` | `True` | Keep it. The sample IAM policy only allows the fault on volumes with this tag |
| `resourceTags` `FIS-Application` | `<YOUR APPLICATION>` | The application tag value on the volumes to target |
| `parameters.availabilityZoneIdentifier` | `<YOUR AVAILABILITY ZONE>` | The Availability Zone of the volumes, for example `us-east-1a`. The action requires all target volumes to be in one Availability Zone |
| `selectionMode` | `ALL` | Use `COUNT(n)` or `PERCENT(n)` to affect only part of the volumes |
| `emptyTargetResolutionMode` | `fail` | The experiment fails when no volume matches the tags in the Availability Zone |

To run the experiment against volumes in more than one Availability Zone, add one target and one action for each Availability Zone.

## Pause duration and the NVMe I/O timeout

The Linux NVMe driver fails an I/O request after `nvme_core.io_timeout` seconds. To test how your operating system and application react to a request that times out, set the `duration` of the action **equal to or greater than** `nvme_core.io_timeout`. With a shorter duration the I/O is only delayed and completes when the pause ends, so the application sees a stall and no error. In one test with a pause of 28 seconds and the default timeout, writes stayed blocked for the full pause and then completed.

On Amazon Linux 2023 the timeout that applies to an EBS volume is the per-device value in `/sys/block/<device>/queue/io_timeout` (milliseconds). A udev rule (`70-ec2-nvme-devices.rules`) sets it to the maximum for every EBS device, so the `nvme_core.io_timeout` boot parameter does not change it: in a test with `nvme_core.io_timeout=30` on the kernel command line, the EBS devices still had the maximum. With the per-device value set to 5000 (5 seconds) and a pause of 120 seconds, synced writes blocked for about 30 seconds, then one returned `EIO`, later writes blocked again, and ext4 with `errors=remount-ro` ended read-only (`EROFS`). With the same 5 seconds and a pause of 28 seconds, writes only blocked and then completed. Plan for a pause several times longer than the timeout.

This guidance applies only when `nvme_core.io_timeout` is lower than the maximum. If `nvme_core.io_timeout` is at its maximum, `4294967295` on the test instance, the driver never fails the request. A pause then only stalls I/O for its whole duration and never returns an error (`EIO`), however long the duration is. To test the error path, lower the per-device timeout on the instance, or use [`ebs-volume-io-error-injection`](../ebs-volume-io-error-injection/README.md).

Read the value on an instance of the application:

```bash
cat /sys/module/nvme_core/parameters/io_timeout
cat /sys/block/nvme1n1/queue/io_timeout
```

See [NVMe I/O operation timeout for Amazon EBS volumes](https://docs.aws.amazon.com/ebs/latest/userguide/timeout-nvme-ebs-volumes.html) and [Pause I/O fault injection](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-fis-pause-io.html).

## Parameters

| Parameter | Default | Description |
| --- | --- | --- |
| `duration` | `PT5M` | How long I/O is paused, from one second to 12 hours, in ISO 8601 format. If the duration is short, such as `PT5S`, the experiment can take longer to complete because of the time it takes to initialize it |

## How it works

FIS resolves the target volumes from the tags and the Availability Zone, then calls `PauseVolumeIO` on them. I/O stays paused for the duration or until the experiment is stopped. While I/O is paused, the volume status changes to `impaired` within 120 seconds, `VolumeStalledIOCheck` is `1` after the pause exceeds 60 seconds, `VolumeQueueLength` is above zero and `VolumeReadOps` and `VolumeWriteOps` are `0`.

## Stop Conditions

The template does not contain a CloudWatch alarm stop condition. It uses `{"source": "none"}`, so the experiment runs until it completes or until you stop it. Without a stop condition, the experiment runs until the duration ends or until you stop it. Stopping the experiment removes the fault and I/O returns to normal.

To add a CloudWatch alarm as a stop condition, replace the `stopConditions` entry in the template with the following, using the ARN of an alarm that you own:

```json
"stopConditions": [
    {
        "source": "aws:cloudwatch:alarm",
        "value": "arn:aws:cloudwatch:<YOUR REGION>:<YOUR AWS ACCOUNT>:alarm:<YOUR GUARD ALARM>"
    }
]
```

Choose an alarm on a metric that the fault does not move by itself, such as the error rate of a service that must stay healthy. An alarm on the write latency or the I/O of the targeted volumes stops the experiment at once. The FIS role needs `cloudwatch:DescribeAlarms`, which the sample policy contains. See [Stop conditions](https://docs.aws.amazon.com/fis/latest/userguide/stop-conditions.html).

FIS refuses to start an experiment when a stop condition alarm is not in the `OK` state, for example when it is in `ALARM` or `INSUFFICIENT_DATA`. Check the alarm state before you start the experiment:

```bash
aws cloudwatch describe-alarms --alarm-names <YOUR GUARD ALARM> --query 'MetricAlarms[].StateValue' --output text
```

Make sure that the alarm reports data, because an alarm that treats missing data as breaching stays out of the `OK` state.

## Observability and stop conditions

Stop conditions are based on an AWS CloudWatch alarm based on an operational or 
business metric requiring an immediate end of the fault injection. This 
template makes no assumptions about your application and the relevant metrics 
and does not include stop conditions by default.

Signals to watch during the experiment: the CloudWatch metrics `VolumeStalledIOCheck`, `VolumeQueueLength`, `VolumeReadOps` and `VolumeWriteOps` of the target volumes, the `StatusCheckFailed_AttachedEBS` metric of the attached instances, and your application's request error rate and latency.

## Next Steps
As you adapt this scenario to your needs, we recommend:
1. Reviewing the tag names you use to ensure they fit your specific use case.
2. Identifying business metrics tied to the application that uses the targeted volumes.
3. Creating an Amazon CloudWatch metric and Amazon CloudWatch alarm to monitor the impact of the fault.
4. Adding a stop condition tied to the alarm to automatically halt the experiment if critical thresholds are breached.
5. Running the experiment twice, once with a duration shorter than `nvme_core.io_timeout` and once with a duration longer, and comparing what your application sees.
6. Scoping the sample IAM policy to the specific volumes and instances you test.

## Import Experiment
You can import the json experiment template into your AWS account via cli or aws cdk. For step by step instructions on how, [click here](https://github.com/aws-samples/fis-template-library-tooling).
