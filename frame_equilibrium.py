"""Sparse force/displacement refinement for one- and two-plane beam contact.

The compliance integrals J,H are those used in assembling each beam element.
Keeping its two independent end actions per plane avoids subtracting large
nearly equal displacement-stiffness products on short elements.
"""
import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu


def element_maps(length, J, H):
    """Return equilibrium T and flexibility F, with T.T @ u = F @ p.

    Per plane p is (left shear, left nodal couple), for the elastic part
    only. Moment = x*p[0] - p[1]. Fixed-end distributed actions are
    already included in the assembled RHS and are restored in recovery.
    """
    T = np.array([[1., 0.], [0., 1.], [-1., 0.], [length, -1.]])
    if J.ndim == 1:
        return T, np.array([[J[2]+H[0], -J[1]], [-J[1], J[0]]])
    # Interleave vertical and lateral action pairs at each node.
    T = np.kron(np.eye(2), T)[[0, 1, 4, 5, 2, 3, 6, 7]]
    F = np.empty((4, 4))
    F[::2, ::2] = J[2]+H[0]
    F[1::2, 1::2] = J[0]
    F[::2, 1::2] = F[1::2, ::2] = -J[1]
    return T, F


def solve_mixed(a, force, eps, initial=None):
    """Try an active set. Return None if this start cannot be certified."""
    n = len(force)
    elements = a['elements']
    width = len(elements[0].dofs)//2
    m = width*len(elements)
    B = a['B']
    g0 = a['gap0']
    limits = a['k']
    diag = np.divide(1., limits, out=np.zeros_like(limits), where=limits > 0)
    # Column block i is the equilibrium map for element i.
    dofs = np.array([e.dofs for e in elements])
    rows = np.repeat(dofs.ravel(), width)
    cols = (np.arange(m).reshape(-1, 1, width)+np.zeros((1, 2*width, 1), dtype=int)).ravel()
    entries = np.asarray([e.maps[0] for e in elements]).ravel()
    T = sparse.csc_matrix((entries, (rows, cols)), shape=(n, m))
    F = sparse.block_diag([e.maps[1] for e in elements], format='csc')
    fixed = np.unique(a['fixed'])
    free = np.setdiff1d(np.arange(n), fixed)
    G = T[free, :]
    freeB = B[:, free].tocsr()
    # Initial stabilization selects a position for otherwise free unloaded
    # parts. The final residual below excludes all stabilizing forces.
    base = sparse.bmat([[eps*sparse.eye(len(free)), G], [G.T, -F]], format='csc')
    rhs = np.r_[force[free], np.zeros(m)]
    active = set(np.flatnonzero(g0 <= 1e-10) if initial is None else initial)
    seen = set()
    for step in range(1, min(300, 3*len(g0)+12)):
        key = tuple(sorted(active))
        if key in seen:
            return None
        seen.add(key)
        indices = np.asarray(key, dtype=int)
        if len(indices):
            C = sparse.hstack([freeB[indices], sparse.csr_matrix((len(indices), m))], format='csc')
            H = sparse.bmat([[base, -C.T], [-C, -sparse.diags(diag[indices])]], format='csc')
            b = np.r_[rhs, g0[indices]]
        else:
            H, b = base, rhs
        try:
            factor = splu(H)
            z = factor.solve(b)
            for _ in range(2):
                z += factor.solve(b - H @ z)
        except RuntimeError:
            return None
        if not np.isfinite(z).all():
            return None
        u = np.zeros(n)
        u[free] = z[:len(free)]
        p = z[len(free):len(rhs)]
        lam = np.zeros(len(g0))
        lam[indices] = z[len(rhs):]
        # Release a contact in tension before adding a violated inequality.
        # For a tie, slack is admissible and compression is not.
        if len(indices) and lam.min() < -1e-7:
            active.remove(int(lam.argmin()))
            continue
        gaps = g0 + B @ u
        trial = gaps.copy()
        trial[indices] = np.inf
        if len(trial) and trial.min() < -1e-10:
            active.add(int(trial.argmin()))
            continue
        lam = np.maximum(lam, 0.)
        residual = T @ p - force - B.T @ lam
        c_error = np.max(np.abs(G.T @ u[free] - F @ p), initial=0.)
        if c_error > 1e-9 or np.max(abs(gaps[indices]+diag[indices]*lam[indices]), initial=0.) > 1e-9:
            return None
        if np.max(abs(residual[free]+eps*u[free]),initial=0.) > max(1.e-5,abs(a['total'])*1.e-9):
            return None
        for e,actions in zip(elements, p.reshape(-1, width)):
            e.end_force = e.maps[0] @ actions - e.f
        energy = .5*(p @ (F @ p) + np.dot(diag, lam**2) + eps*(u @ u)) - force @ u
        return u, gaps, lam, residual, step, float(energy), float(c_error)
    return None
