import sys

# Verification must not create __pycache__ inside read-only source directories.
sys.dont_write_bytecode = True
