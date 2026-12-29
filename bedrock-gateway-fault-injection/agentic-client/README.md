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

## Amazon Bedrock Gateway route (preview)

Amazon Bedrock Gateway is in preview release and is subject to change. Use it with test data only.

Set `PRIMARY_ROUTE_MODE=bedrock-gateway` to send the primary route through a gateway instead of calling `Converse` directly. A gateway serves the Anthropic Messages, OpenAI Chat Completions, and OpenAI Responses APIs and does not serve `Converse` or `InvokeModel`, so in this mode the client signs an Anthropic Messages request to:

```text
https://bedrock-runtime.<PRIMARY_REGION>.amazonaws.com/gateway/<GATEWAY_ID>/anthropic/v1/messages
```

The gateway path uses the same Bedrock Runtime hostname as a direct call. The ECS client-path latency and packet-loss templates therefore impair the gateway route without any template change. The fallback route stays a direct `Converse` call in `FALLBACK_REGION`.

| Variable | Meaning |
|---|---|
| `PRIMARY_ROUTE_MODE` | `direct` (default) or `bedrock-gateway` |
| `GATEWAY_ID` | Gateway ID, for example `gw_EXAMPLE1234567890abcd`; required in gateway mode |
| `GATEWAY_MODEL` | Model name the gateway policy serves, such as an alias; required in gateway mode |
| `MODEL_ID` | In gateway mode, the model or inference profile ID for the direct fallback route |

Add `task-role-gateway-policy.json` to the task role in gateway mode. The gateway authorizes the caller on the gateway ARN and on every model the request can run on. Grant the inference profile and foundation model ARNs with the trailing wildcard shown in the policy; the gateway resolves an alias to a model ID that can differ from the dated ID that `ListInferenceProfiles` returns.

The client reads the gateway response headers and logs `x-amzn-gateway-retries` and `x-amzn-gateway-provider`. A response that carries `x-amzn-gateway-refusal` is a policy decision, such as a spend limit, a rate limit, or `access_denied`. The client does not retry a policy refusal and does not fall back, because a direct fallback would bypass the control that refused the request. It publishes `GatewayPolicyRefusal` and `AgentTaskFailure` instead. Network failures, timeouts, and provider errors without that header follow the normal retry and fallback path.

Gateway routing rules cannot move a request between Amazon Bedrock geographies, and gateway failover applies only to the Responses API. For a model served on the Messages API, the gateway offers same-provider retries and the cross-Region inference profile only, so client-side fallback remains the control this workload tests.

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
