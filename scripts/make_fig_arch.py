#!/usr/bin/env python3
"""IEEE single-column architecture diagram of the Dockerized AURA v2 stack."""
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

OUT = Path(__file__).resolve().parents[1] / "paper" / "figures" / "fig_arch.pdf"

# IEEE single column is 3.5 in. Type-42 fonts stay editable in the PDF.
plt.rcParams.update(
    {
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "font.family": "sans-serif",
        "font.sans-serif": ["DejaVu Sans"],
        "font.size": 6.2,
        "savefig.dpi": 300,
        "savefig.facecolor": "white",
        "savefig.edgecolor": "white",
        "savefig.bbox": "standard",
        "savefig.pad_inches": 0.02,
    }
)


def rbox(ax, x, y, w, h, fc, ec="#2c2c2c", lw=0.55, rad=0.55):
    ax.add_patch(
        FancyBboxPatch(
            (x, y),
            w,
            h,
            boxstyle=f"round,pad=0.02,rounding_size={rad}",
            facecolor=fc,
            edgecolor=ec,
            linewidth=lw,
            joinstyle="round",
        )
    )


def label(ax, x, y, text, size=6.2, weight="normal", color="#1a1a1a"):
    ax.text(x, y, text, ha="center", va="center", fontsize=size, fontweight=weight, color=color)


def arrow(ax, a, b, style="-|>"):
    ax.add_patch(
        FancyArrowPatch(
            a,
            b,
            arrowstyle=style,
            mutation_scale=6.5,
            linewidth=0.65,
            color="#333333",
            shrinkA=0.4,
            shrinkB=0.4,
            clip_on=False,
        )
    )


def main() -> None:
    fig, ax = plt.subplots(figsize=(3.5, 2.22))
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 64)
    ax.set_axis_off()
    fig.patch.set_facecolor("white")
    ax.set_facecolor("white")

    # Control plane. The agent box is wide enough that A_sl stays off the border.
    rbox(ax, 1.0, 40.2, 33.4, 21.6, "#F6E6D4")
    label(ax, 17.7, 57.6, "Agents", size=6.6, weight="bold")
    label(ax, 17.7, 52.4, r"$A_{\mathrm{sl}}$  rule / Ollama LLM", size=4.9)
    label(ax, 17.7, 47.6, r"$A_{\mathrm{en}}$  rule / LinUCB", size=4.9)
    label(ax, 17.7, 43.4, "heterogeneous", size=4.8, color="#444444")

    rbox(ax, 36.6, 40.2, 62.2, 21.6, "#D7E7F6")
    label(ax, 67.7, 57.6, "AURA Arbiter", size=7.0, weight="bold")
    label(ax, 67.7, 53.6, "four sequential gates", size=5.2, color="#333333")
    gates = [
        (38.4, 46.4, 28.6, 5.2, "1  Freshness / TTL"),
        (68.6, 46.4, 28.6, 5.2, "2  Deadband"),
        (38.4, 40.8, 28.6, 5.2, "3  Dwell"),
        (68.6, 40.8, 28.6, 5.2, "4  Atomic composite"),
    ]
    for x, y, w, h, text in gates:
        rbox(ax, x, y, w, h, "#FFFFFF", lw=0.4, rad=0.35)
        label(ax, x + w / 2, y + h / 2, text, size=4.7)

    arrow(ax, (34.6, 51.0), (36.4, 51.0))

    # Shared quota file, written only by the arbiter
    rbox(ax, 36.6, 28.6, 62.2, 8.2, "#E4F3E4")
    label(ax, 67.7, 33.6, "/dev/shm/aura_quota.json", size=6.0, weight="bold")
    label(ax, 67.7, 30.6, "tmpfs  ·  arbiter write-only", size=5.2, color="#333333")
    arrow(ax, (67.7, 40.0), (67.7, 37.0))

    # Data plane
    rbox(ax, 1.2, 2.2, 22.4, 22.4, "#F3F3F3")
    label(ax, 12.4, 19.6, "Open5GS", size=6.6, weight="bold")
    label(ax, 12.4, 15.4, "AMF / SMF / UPF", size=4.6)
    label(ax, 12.4, 11.6, "2 slices", size=5.2)
    label(ax, 12.4, 7.6, "core", size=5.0, color="#444444")

    rbox(ax, 27.2, 2.2, 27.2, 22.4, "#E7EEF8")
    label(ax, 40.8, 20.2, "OCUDU gNB", size=6.2, weight="bold")
    label(ax, 40.8, 16.2, "10 MHz  Band 3 FDD", size=4.55)
    label(ax, 40.8, 12.4, "aura_quota_bridge", size=4.9)
    label(ax, 40.8, 8.6, "MAC scheduler", size=4.9)

    rbox(ax, 57.2, 2.2, 19.0, 22.4, "#F7F1E4")
    label(ax, 66.7, 16.2, "GNU Radio", size=5.2, weight="bold")
    label(ax, 66.7, 11.6, "ZMQ broker", size=4.8)

    rbox(ax, 78.4, 13.6, 20.6, 11.0, "#F8E4D8")
    label(ax, 88.7, 20.0, "UE1", size=5.6, weight="bold")
    label(ax, 88.7, 16.6, "OWD probe", size=4.7)

    rbox(ax, 78.4, 2.2, 20.6, 10.6, "#E5F2E4")
    label(ax, 88.7, 8.4, "UE2", size=5.6, weight="bold")
    label(ax, 88.7, 5.0, "UDP throughput", size=4.1)

    arrow(ax, (23.8, 13.4), (27.4, 13.4), style="<|-|>")
    arrow(ax, (54.6, 13.4), (57.0, 13.4), style="<|-|>")
    arrow(ax, (76.4, 18.8), (78.2, 18.8), style="<|-|>")
    arrow(ax, (76.4, 7.6), (78.2, 7.6), style="<|-|>")
    # Quota file feeds the OCUDU MAC scheduler (left side of the quota bar).
    arrow(ax, (40.8, 28.4), (40.8, 24.8))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT, dpi=300)
    plt.close(fig)
    print(OUT)


if __name__ == "__main__":
    main()
