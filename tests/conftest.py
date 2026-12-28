"""The tests are trusted operators of the job API, which is closed otherwise. test_console_security.py checks the closed state."""
import os

os.environ["TENSORRAMP_TRUSTED_JOB_API"] = "1"
