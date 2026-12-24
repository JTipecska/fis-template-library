# Agentic Bedrock failover client

This test workload runs an agentic Bedrock request loop for the direct ECS client-path FIS templates. It calls the primary source Region, retries transient failures with bounded backoff, switches to the fallback source Region, executes a deterministic `lookup_weather` tool call, and publishes workload metrics to CloudWatch.

## ECS prerequisites

The ECS task definition must include:

- `networkMode: awsvpc`.
- `pidMode: task`.
- `enableFaultInjection: true`.
- An SSM agent sidecar from the AWS FIS ECS task-action documentation.
- `MANAGED_INSTANCE_ROLE_NAME` set to the SSM managed-instance role.
- A task role based on `task-role-policy.json`.
- An ECS execution role with `AmazonECSTaskExecutionRolePolicy`.
- A task tag `FIS-Ready=True`.
- Enough memory for the SSM sidecar. The root sidecar image installs dependencies at startup; allocate at least 2 GiB to that sidecar or use the AWS FIS non-root image for the task architecture.

The task definition must use the AWS FIS SSM agent setup and must not enable ECS Exec when using the root SSM agent image. The AWS FIS task-action documentation is the source of truth for the sidecar command and architecture-specific non-root image.

## Environment

| Variable | Meaning |
|---|---|
| `PRIMARY_REGION` | Bedrock Runtime source Region to impair |
| `FALLBACK_REGION` | Bedrock Runtime source Region used after primary failure |
| `MODEL_ID` | Active model available in both source Regions |
| `WORKLOAD_ID` | CloudWatch metric dimension |
| `READ_TIMEOUT_SECONDS` | Client read timeout; set below the latency fault for timeout testing |
| `MAX_ATTEMPTS` | Maximum attempts per route before fallback or failure |
| `DURATION_SECONDS` | Workload duration |
| `REQUEST_INTERVAL_SECONDS` | Delay between agent tasks |

The client creates a fresh Bedrock Runtime client for each attempt. This prevents an already-established HTTP connection from hiding a newly injected client-path fault.

## Metrics

The workload publishes metrics in the `Bedrock/FIS` namespace:

- `PrimarySuccess`
- `PrimaryError`
- `FallbackInvocation`
- `AgentTaskSuccess`
- `AgentTaskFailure`
- `ToolCallCompleted`
- `ToolCallMiss`
- `InvocationLatencyMs`
- `FailoverSeconds`

The application logs do not include prompts, model responses, credentials, or tool inputs beyond the deterministic test city.
