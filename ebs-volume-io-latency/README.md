# AWS Fault Injection Service Experiment: EBS Volume I/O Latency

This is an experiment template for use with AWS Fault Injection Service (FIS) and fis-template-library-tooling. This experiment template requires deployment into your AWS account and requires resources in your AWS account to inject faults into.

THIS TEMPLATE WILL INJECT REAL FAULTS! THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT
HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE

## Description

This experiment adds latency to the I/O of all tagged Amazon EBS volumes in one Availability Zone, using the native `aws:ebs:volume-io-latency` action. I/O is slowed down and completes without an error. The template is generic and is not tied to a database or operating system. It adds latency to writes on all matching volumes and, at the minimum allowed share, to reads.

The action does not make writes fail with an error and does not support EBS Multi-AZ volumes. To test an application against failed writes, or to test Multi-AZ volumes, use the [`ebs-volume-io-error-injection`](../ebs-volume-io-error-injection/README.md) experiment. To stop I/O completely, use [`ebs-volume-pause-io`](../ebs-volume-pause-io/README.md).

## Hypothesis

When write latency of the EBS volumes of {application} in {availability zone} rises to {latency} ms, the application's write health check detects the slowdown within {x} seconds, the application fails over or sheds the affected Availability Zone within {y} seconds, and loses no acknowledged write. Below {threshold} ms the health check does not trigger a failover.

### What does this enable me to verify?

* That a write latency detector triggers at its threshold and not below it. Run the experiment twice, once with a latency just below the threshold and once just above it
* That your monitoring shows the slowdown (the `VolumeTotalWriteTime` and `VolumeWriteOps` CloudWatch metrics, and application latency)
* That your application degrades in a controlled way when storage is slow, and recovers when latency is removed

## Prerequisites

Before running this experiment, ensure that:

1. You have the necessary permissions to execute the FIS experiment.
2. The IAM role specified in the `roleArn` field has the required permissions to inject volume I/O latency (sample policy `ebs-volume-io-latency-iam-policy.json`, trust policy `fis-iam-trust-relationship.json`).
3. The EBS volumes you want to target have the `FIS-Ready=True` tag and the `FIS-Application` tag.
4. All target volumes are in the same Availability Zone. The volumes cannot be attached to instances on an Outpost.
5. The target volumes are single-AZ volumes. [EBS Multi-AZ volumes](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-multi-az-volumes.html) do not support AWS FIS.
6. You run the experiment against non-production volumes first.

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

## Parameters

| Parameter | Default in the template | Description |
| --- | --- | --- |
| `writeIOLatencyMilliseconds` | `250` | Latency added to write I/O, from 10 ms (1 ms for io2 volumes) to 60 seconds |
| `writeIOPercentage` | `100` | Percentage of write I/O operations that receive the latency, from 0.1 to 100 |
| `readIOLatencyMilliseconds` | `10` | Latency added to read I/O, same range as the write latency |
| `readIOPercentage` | `0.1` | Percentage of read I/O operations that receive the latency. The minimum is 0.1, so reads are almost unaffected |
| `duration` | `PT5M` | How long the latency is injected, from one second to 12 hours, in ISO 8601 format |

The action defaults are 100 percent and 100 ms for reads and writes when a parameter is left out. The template therefore sets the read values explicitly. To slow down reads as well, raise `readIOPercentage` and `readIOLatencyMilliseconds`.

## How it works

FIS resolves the target volumes from the tags and the Availability Zone, then calls `InjectVolumeIOLatency` on them. The latency is removed when the duration ends or when the experiment is stopped.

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

Signals to watch during the experiment: the CloudWatch metrics `VolumeTotalWriteTime`, `VolumeWriteOps` and `VolumeQueueLength` of the target volumes (average write latency is `VolumeTotalWriteTime` divided by `VolumeWriteOps`), the write latency measured by your application, and its request error rate.

## Next Steps
As you adapt this scenario to your needs, we recommend:
1. Reviewing the tag names you use to ensure they fit your specific use case.
2. Identifying business metrics tied to the application that uses the targeted volumes.
3. Creating an Amazon CloudWatch metric and Amazon CloudWatch alarm to monitor the impact of the fault.
4. Adding a stop condition tied to the alarm to automatically halt the experiment if critical thresholds are breached.
5. Choosing the write latency from your own detection threshold, and running the experiment once just below it and once just above it.
6. Scoping the sample IAM policy to the specific volumes you test.

## Import Experiment
You can import the json experiment template into your AWS account via cli or aws cdk. For step by step instructions on how, [click here](https://github.com/aws-samples/fis-template-library-tooling).
