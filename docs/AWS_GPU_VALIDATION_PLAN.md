# First AWS GPU validation: plan

**Status (2026-12-27): design only. Nothing was created, no AWS account was accessed, and nothing here is approved.** Prices are estimates from public pages, not from the account.

**Goal:** a real remote Linux GPU worker, authenticated to TensorRamp, runs an admitted training job, recovers from a crash and gives its GPU back with proof.

## Recommendation

| | |
|---|---|
| Region | `us-east-1`, both machines in one availability zone |
| GPU worker | `g4dn.xlarge`: one T4 (16 GB), 4 vCPU, 16 GiB |
| Control plane | `m7i-flex.large`: 2 vCPU, 8 GiB, no GPU |
| Planned time | 3 to 4 hours, once |
| Expected cost | **about $3** before tax |
| Hard limits | **4 hours of GPU time; $10 in total**. Stop and ask at $5 |

**Why the T4:** it is the cheapest option, the earlier manual runs used the same model, and it is enough for the small test model. `g5.xlarge` (A10G) and `g6.xlarge` (L4) work with the same plan.

## Cost

| Item | Rate used | Amount | Cost |
|---|---:|---:|---:|
| `g4dn.xlarge` | $0.526/h | 4 h | $2.10 |
| `m7i-flex.large` | $0.0958/h | 4 h | $0.38 |
| Disks, gp3, 150 + 30 GB, deleted within a day | $0.08 per GB-month | 24 h | $0.47 |
| Two public IPv4 addresses | $0.005/h each | 4 h | $0.04 |
| Downloads into AWS | $0 | about 5 GB | $0.00 |
| Evidence out of AWS | usually $0 at this size | below 1 GB | $0.00 |
| **Total** | | | **about $3.00** |

| Other GPU, 4 hours | Rate used | Total instead |
|---|---:|---:|
| `g6.xlarge` | $0.805/h | about $4.11 |
| `g5.xlarge` | $1.006/h | about $4.92 |

- **The main risk is forgetting it.** A `g4dn.xlarge` left on costs about $12.60 a day, or $384 a month.
- **Uncertain:** the rates come from price-comparison sites and must be checked on the AWS page on the day. Tax is not included. The 150 GB disk is a guess, because the size of the machine image is not published.
- **Not used, to save cost:** NAT gateway ($0.045/h plus traffic), load balancer, RDS, EKS, snapshots, S3.

**Credits:** you reported promotional credits. Balance, expiry and covered services are unknown to this project. AWS applies a credit only to the services listed with it in the Billing console. Plan as if you pay the full amount.

## Before anything is created

You check these in the console; no agent does it.

1. **GPU quota.** "Running On-Demand G and VT instances" is **0** for new accounts. This plan needs 4 vCPU. An increase can take days and may be refused.
2. **Credits:** balance, expiry, and that EC2 is covered.
3. **Budget:** an alarm at $5 and at $10. An AWS budget only warns, hours late. It does not stop anything.
4. **Prices** of the two instance types.
5. The current ID of the machine image "Deep Learning Base OSS Nvidia Driver GPU AMI (Ubuntu 24.04)". The release checked for this plan has driver 595.112.07, Docker and the NVIDIA toolkit 1.20.2.

## Topology

```text
your Mac --- AWS Session Manager (no open port) ---+
                                                   |
  one VPC, one subnet, one availability zone       v
  +--------------------------------+   TLS 9443, 9444   +-----------------------------+
  | control plane                  | <----------------- | GPU worker                  |
  |  PostgreSQL (loopback)         |    private address |  worker_agent               |
  |  remote_server (private addr.) |                    |  Docker, NVIDIA toolkit     |
  |  Prometheus, Grafana (loopback)|                    |  training container         |
  |  CA key, checkpoint store      |                    |   (no network, one GPU)     |
  +--------------------------------+                    +-----------------------------+
```

- **Incoming:** nothing from the internet. The control plane accepts ports 9443 and 9444 from the worker's security group only. Close 9444 after enrollment. The worker accepts nothing.
- **Outgoing:** HTTPS during setup, for packages and Session Manager. Afterwards the worker needs only the control plane and Session Manager. The public addresses exist only because a NAT gateway costs more.
- **IAM:** one role for both machines with `AmazonSSMManagedInstanceCore` and nothing else. No access keys on any machine.
- **Metadata service:** version 2 required, hop limit 1, so that a container cannot use the machine's role.
- **Disks:** encrypted, deleted with the instance.
- **Secrets:** the CA is created on the control plane and stays there. The invitation is valid for 15 minutes and is moved through Session Manager. The database password is generated there.
- **Session Manager from the Mac** needs AWS credentials and a plugin on the Mac. Both need your approval. The browser console works without them.

## Steps

| | Work | Time | Stop if |
|---|---|---:|---|
| **A** | Create both machines with the automatic shutdown below; install the locked packages; build the CUDA image on the worker | 60 min | Quota refused, or the build fails twice |
| **B** | `host` and `isolation` checks; enroll over real TLS between the machines; approve one GPU | 40 min | Any isolation check fails |
| **C** | The small job; then the drills in `CUDA_WORKER.md`: agent crash, container crash, lost connection, foreign process, second job. Save evidence after each | 75 min | A GPU is released without proof, or a result is accepted twice |
| **D** | Copy evidence and database dump; revoke the worker; terminate both machines; check for leftovers | 30 min | - |

**Not in the first session:** the pretrained Qwen model, QLoRA and preemption. The pretrained model needs about 1 GB more, and the path into the container is not built. It should follow after this session has passed.

**MLflow:** the tracking event is stored on the control plane. The existing publisher sends it from the Mac through a Session Manager tunnel, so that MLflow is not installed in AWS.

**Prometheus and Grafana** run on the control plane with the two images already used here. The worker server's metrics listen on loopback, so on Linux both containers need host networking. This variant of the Compose file does not exist yet and has to be written before the session.

## Automatic shutdown

Three independent limits, because one can fail:

1. Both instances are created with "shutdown behaviour: terminate".
2. The first command on each machine is `sudo shutdown -h +240`. After four hours it removes itself, even if nobody is connected.
3. A phone alarm for you at 3 h 30 min.

## Failures

| If | Then |
|---|---|
| No capacity for the instance type | Try another zone once, then stop. No larger type without asking |
| Session Manager does not connect | Do not open SSH. Terminate and find the cause first |
| FP16 overflow stops the test job | Record it as a result. Fix it locally, not on the running machine |
| GPU quarantined for good | Save evidence, then terminate the machine. The reservation stays quarantined in the saved database. That is the correct result |
| Cost reaches $5 | Save evidence, terminate, ask |
| Mac offline | The machines continue and remove themselves |

## Check that nothing is left

In the region used, all of these must be empty or as before: instances (terminated), volumes, snapshots, Elastic IPs, network interfaces, the two security groups, the IAM role, the VPC if one was created. Look at the bill again after 24 and 48 hours, because it arrives late.

## What this would and would not prove

**Would prove**, for one GPU model and one driver: discovery, isolation, exclusive use, TLS between two machines, managed FP16 training, recovery on the same GPU, reclamation with proof.

**Would not prove:** several GPUs in one machine, MIG, other drivers, spot interruptions, a hostile workload, long runs, training quality, or performance beyond this small job.

## Approval needed

1. AWS sign-in by you, and the exact way commands are run.
2. The two instances, their disks, the security groups and the role above.
3. The downloads in `CUDA_WORKER.md` (about 4 GB) on the worker, plus the PostgreSQL, Prometheus and Grafana images on the control plane.
4. Copying the uncommitted source code to the two machines.
5. The limits: 4 hours, $10.

## Sources

Prices, checked 2026-12-27: [g4dn.xlarge](https://www.doit.com/compute/spot/us-east-1/g4dn.xlarge), [g5.xlarge](https://www.doit.com/compute/spot/us-east-1/g5.xlarge), [g6.xlarge](https://instances.vantage.sh/aws/ec2/g6.xlarge?region=us-east-1), [m7i-flex.large](https://www.economize.cloud/resources/aws/pricing/ec2/m7i-flex.large/). Credits: [AWS credits](https://aws.amazon.com/awscredits/). Check on the day: [EC2](https://aws.amazon.com/ec2/pricing/on-demand/), [EBS](https://aws.amazon.com/ebs/pricing/), [VPC](https://aws.amazon.com/vpc/pricing/), [EC2 quotas](https://docs.aws.amazon.com/ec2/latest/instancetypes/ec2-instance-quotas.html), [machine images](https://docs.aws.amazon.com/dlami/latest/devguide/appendix-ami-release-notes.html).
