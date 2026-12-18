# SPDX-License-Identifier: Apache-2.0

"""A stand-in for a training script. It imports nothing from Ocura OSS."""

import argparse

parser = argparse.ArgumentParser()
parser.add_argument("--lr", type=float, default=0.1)
args = parser.parse_args()
loss = 1.0
for _ in range(200):
    loss -= args.lr * loss * 0.05
print(f"lr={args.lr} loss={loss:.4f}")
