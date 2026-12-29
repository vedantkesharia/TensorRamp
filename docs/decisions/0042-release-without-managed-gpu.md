# 0042: Release without a managed GPU

Status: **accepted by the owner on 2026-12-29.**

## Situation

The GPU quota is active, but AWS offers no GPU machine on the Free account plan. The owner keeps that plan.

## Decisions

- **No AWS GPU session in the current scope,** no account upgrade, no way around the restriction. The approval of GPU session 1 is withdrawn.
- **The managed CUDA code stays, unchanged and switched off.** It is tested against stand-ins and called *simulated*.
- **The release gets its own criteria** (`../RELEASE_PLAN.md`). The unmet GPU criteria in `../PROJECT_ACCEPTANCE.md` stay open; they are not removed or reworded into something that passed.
- **Two CPU machines replace one** as the strongest cloud evidence. Kubernetes follows in its own session, after the present charts ran on the Mac.
- **No notebook worker.** It could not prove isolation or release, and it would need a way in from the internet.
- **A second, independent end for every AWS machine:** a schedule in AWS itself, besides the timers on the machine.

## Consequence

The project can finish as a verified CPU platform with GPU training code measured by hand. It cannot claim managed GPU execution.
