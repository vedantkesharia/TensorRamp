"""The real worker agent on a SIMULATED NVIDIA host. Arguments: host directory, then those of `worker_agent run`."""
import os
import sys

from gpu_support import SimulatedHost
from tensorramp import nvidia, worker_agent

os.environ["PATH"] = sys.argv[1] + "/bin:" + os.environ["PATH"]
nvidia.NvidiaHost = lambda: SimulatedHost(sys.argv[1])
worker_agent.main(["run", *sys.argv[2:]])
