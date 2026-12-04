def box_iou(left, right):
    """Return the common area as a share of the union of two xyxy boxes."""
    lx, ly, rx, ry = left
    ll, lt, rr, rb = right
    intersection = max(0, min(rx, rr) - max(lx, ll)) * max(0, min(ry, rb) - max(ly, lt))
    union = (rx - lx) * (ry - ly) + (rr - ll) * (rb - lt) - intersection
    return intersection / union if union > 0 else 0
