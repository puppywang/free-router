"""Bounded linear optimization around an already feasible routed board."""

from __future__ import annotations

import numpy as np


def maximize(cost, equal, limits, budget, *, travel=None, allow_stationary=False, dual=None):
    """Solve max cost @ x, E x = 0, A x <= b, from x = 0. Return no guess on exhaustion."""
    if dual is not None:
        dual.clear()
        if travel is not None:
            raise ValueError("Dual bounds require an unpenalised objective")
    n = len(cost)
    # Reduce the direction and length equalities before building the dictionary.
    # Eliminate pivots in fixed order so that ties survive a saved-job replay.
    basis = np.eye(n)
    for row in equal:
        coeff = row @ basis
        if not coeff.size:
            return
        j = np.argmax(np.abs(coeff))
        if abs(coeff[j]) < 1e-9:
            continue
        basis -= np.outer(basis[:, j], coeff / coeff[j])
        basis = np.delete(basis, j, axis=1)
    if not basis.size:
        return
    a = np.array([row for row, _ in limits]) @ basis
    b = np.array([value for _, value in limits], dtype=float)
    if not (np.isfinite(a).all() and np.isfinite(b).all() and (b >= -1e-8).all()):
        return
    c = cost @ basis
    # Free coordinates split into positive and negative parts. Store only
    # nonbasic columns. Each pivot swaps one variable with one slack.
    table = np.column_stack([np.vstack([a, -c]), np.vstack([-a, c]), np.r_[np.maximum(0.0, b), 0.0]])
    width = len(c) * 2
    if travel is not None:
        # Charge both signs of each free coordinate for the total movement
        # of the vertices it controls after eliminating the equalities.
        weights = travel @ np.abs(basis)
        table[-1, :width] += np.tile(weights, 2)
    nonbasic = np.arange(width)
    basic = np.arange(len(b)) + width
    for step in range(budget):
        candidates = np.flatnonzero(table[-1, :-1] < -1e-8)
        if not len(candidates):
            values = np.zeros(len(b) + width)
            values[basic] = table[:-1, -1]
            x = basis @ (values[: len(c)] - values[len(c) : width])
            if (
                np.isfinite(x).all()
                and (allow_stationary or cost @ x > 1e-6)
                and all(abs(row @ x) <= 1e-6 for row in equal)
                and all(row @ x <= value + 1e-6 for row, value in limits)
            ):
                if dual is not None:
                    # The reduced costs of nonbasic slacks are the sparse
                    # inequality multipliers in the original row ordering.
                    for j, label in enumerate(nonbasic):
                        if label >= width and table[-1, j] > 0:
                            dual[int(label-width)] = float(table[-1, j])
                return x, step
            return
        j = candidates[np.argmin(nonbasic[candidates])]
        eligible = np.flatnonzero(table[:-1, j] > 1e-8)
        if not len(eligible):
            return
        ratios = np.maximum(0.0, table[eligible, -1]) / table[eligible, j]
        tied = eligible[ratios <= ratios.min() + 1e-10]
        i = tied[np.argmin(basic[tied])]
        pivot = table[i, j]
        column = table[:, j].copy()
        table[:, j] = 0
        table[i, j] = 1
        table[i] /= pivot
        column[i] = 0
        table -= np.outer(column, table[i])
        basic[i], nonbasic[j] = nonbasic[j], basic[i]


def restore(cost, equal, affine, limits, stats, *, cap=640, charge_failure=False):
    """Recover a full step from zero when some required margins are negative.

    Scale affine offsets and negative bounds by one progress variable. At
    progress zero the origin is feasible. Only progress one is eligible for
    copper reconstruction. Recheck the original unscaled constraints.
    """
    n = len(cost)
    rows = [np.r_[v, 0.0] for v in equal] + [np.r_[v, -rhs] for v, rhs in affine]
    vectors = np.zeros((len(limits) + 1, n + 1))
    if limits:
        vectors[:-1, :n] = np.asarray([r for r, _ in limits])
    rhs = np.array([float(y) for _, y in limits] + [1.0])
    vectors[:-1, -1] = np.maximum(0.0, -rhs[:-1])
    vectors[-1, -1] = 1.0
    stats["solves"] += 1
    result = maximize(
        np.r_[cost, 1e4],
        rows,
        list(zip(vectors, np.maximum(0.0, rhs), strict=True)),
        cap,
        travel=np.full(n + 1, 0.0001),
        # A stationary optimum is a known step count, not budget exhaustion.
        allow_stationary=charge_failure,
    )
    if result is None:
        if charge_failure:
            stats["pivots"] += cap
        return
    point, steps = result
    stats["pivots"] += steps + 1
    x = point[:-1]
    if (
        np.isfinite(point).all()
        and abs(point[-1] - 1.0) <= 1e-8
        and all(abs(v @ x) <= 1e-6 for v in equal)
        and all(abs(v @ x - rhs) <= 1e-6 for v, rhs in affine)
        and all(v @ x <= rhs + 1e-6 for v, rhs in limits)
    ):
        return x
