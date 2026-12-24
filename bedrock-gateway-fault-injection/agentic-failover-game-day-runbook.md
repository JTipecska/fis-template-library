# Bedrock agentic failover game-day runbook

This runbook tests whether an agentic workload can continue when its Bedrock path is impaired. The direct client-path experiment is the primary test. The proxy-response experiment is a separate deterministic protocol test.

## Test contract

Before starting, complete `fallback-test-contract.example.json` as a workload-specific contract and run:

```bash
python3 preflight.py --contract fallback-test-contract.json
```

The contract must identify:

- Primary and fallback source Regions.
- Primary and fallback model or inference-profile IDs.
- Retryable status codes and retry limits.
- Peak requests and token volume.
- Streaming and TTFT expectations.
- Maximum failover and failback times.
- Fallback error-rate threshold.
- Stop-condition alarm.

Run the AWS read-only checks only after replacing every placeholder:

```bash
python3 preflight.py --contract fallback-test-contract.json --aws-readonly
```

The preflight reads model availability and quota metadata. It does not request quota increases or change routing.

## Hypothesis

Write a measurable hypothesis before the experiment. For example:

> If the primary Bedrock path is impaired, the fallback serves all critical agent traffic within the defined failover window, keeps fallback error rate below the defined threshold, and completes required tool calls without duplicate side effects.

## Baseline

Record the following before injecting a fault:

- Agent task success rate.
- Model and source Region.
- Retry count.
- End-to-end latency.
- p90 and p99 latency.
- TTFT for streaming responses.
- Tool-call completion rate.
- Primary and fallback CloudWatch alarm state.

## Direct client-path phases

Run the direct client-path templates against one tagged ECS task first:

1. Start the latency template with a short duration.
2. Observe primary degradation and alarm timing.
3. Confirm bounded retries and backoff.
4. Confirm fallback model or Region selection.
5. Confirm the agent completes its tool calls.
6. Record the first successful fallback response.
7. Confirm the stop condition remains below the safety threshold.
8. Repeat with the packet-loss template.
9. Wait for the fault action to restore the client path.
10. Measure failback according to the application policy.

The client-path templates do not change the AgentCore target, LiteLLM configuration, or application endpoint.

## Proxy-response phases

Run proxy-response mode separately when deterministic status testing is needed:

1. Record the direct gateway or LiteLLM configuration.
2. Configure the temporary authenticated proxy target.
3. Verify a no-fault request reaches real Bedrock.
4. Inject 503 and verify bounded retry and fallback.
5. Inject 429 and verify backoff prevents retry amplification.
6. Inject 529 and verify the same transient handling as 503.
7. Disable the rule and verify recovery.
8. Restore the direct provider or upstream configuration.

Proxy custom headers are asserted at the proxy boundary. LiteLLM may normalize or remove them before they reach the application.

## Agentic checks

A test passes only when the agentic task remains correct, not merely when an HTTP request succeeds. Check:

- The model fallback accepts the same prompt and tool schema.
- No tool call is sent twice because of a retry unless the tool is idempotent.
- Partially completed tool calls are reconciled before fallback.
- The agent does not loop indefinitely between models or Regions.
- The fallback response preserves the expected structured output.
- The task records the fallback reason and attempt number.
- The application can fail back without abandoning in-flight work.

## Measurements

Record timestamps for:

```text
fault start
primary degradation detected
alarm entered ALARM
fallback selected
first successful fallback response
agent task completed
primary recovered
failback completed
```

For each request, record model ID, source Region, attempt number, fallback reason, status code, latency, and tool-call outcome. Use CloudTrail `additionalEventData.inferenceRegion` to confirm the Bedrock processing Region.

## Stop and rollback

Stop the experiment when the application alarm enters `ALARM`, the critical traffic threshold is breached, or agent tool-call correctness is lost. The proxy Automation writes `active=false` before cleanup. The direct network action restores the client path when the action ends or the experiment stops.

Do not delete test resources as part of this runbook. Record the result, update the workload runbook, and schedule the next game day after reviewing the evidence.
