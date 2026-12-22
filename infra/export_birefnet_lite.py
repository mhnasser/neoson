"""Exporta o BiRefNet Lite (swin_v1_tiny) para ONNX com DeformConv nativo.

Roda fora do NeoSon, num ambiente com torch e um clone do BiRefNet; o passo a
passo está em docs/runbooks/media-stickers.md. Com o DeformConv do opset 19, o
onnxruntime recorta com menos da metade da memória do ONNX publicado pelo rembg.
"""

import argparse
import os
import re
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo", type=Path, help="clone de ZhengPeng7/BiRefNet")
    parser.add_argument("weights", type=Path, help="pesos .pth do swin_v1_tiny")
    parser.add_argument("output", type=Path, help="arquivo .onnx de saída")
    parser.add_argument("--size", type=int, default=1024, help="lado da entrada")
    args = parser.parse_args()
    repo, weights = args.repo.resolve(), args.weights.resolve()
    output = args.output.resolve()

    # O BiRefNet escolhe o backbone por índice numa lista do config.py.
    config = repo / "config.py"
    text = config.read_text(encoding="utf-8")
    found = re.search(r"self\.bb = \[(.*?)\]\[\d+\]", text, re.S)
    if found is None:
        sys.exit("config.py do BiRefNet sem a lista de backbones esperada.")
    index = re.findall(r"'([^']+)'", found.group(1)).index("swin_v1_t")
    chosen = f"self.bb = [{found.group(1)}][{index}]"
    config.write_text(text.replace(found.group(0), chosen), encoding="utf-8")

    os.chdir(repo)
    sys.path.insert(0, str(repo))
    import torch
    from models.birefnet import BiRefNet
    from torch.onnx import register_custom_op_symbolic, symbolic_helper
    from utils import check_state_dict

    net = BiRefNet(bb_pretrained=False)
    state = torch.load(weights, map_location="cpu", weights_only=True)
    net.load_state_dict(check_state_dict(state))
    net.eval()

    @symbolic_helper.parse_args(
        "v", "v", "v", "v", "v", "i", "i", "i", "i", "i", "i", "i", "i", "b"
    )
    def deform_conv2d(g, x, w, offset, mask, bias, sh, sw, ph, pw, dh, dw, gr, og, m):
        inputs = [x, w, offset, bias] + ([mask] if m else [])
        return g.op(
            "DeformConv",
            *inputs,
            strides_i=[sh, sw],
            pads_i=[ph, pw, ph, pw],
            dilations_i=[dh, dw],
            group_i=gr,
            offset_group_i=og,
        )

    register_custom_op_symbolic("torchvision::deform_conv2d", deform_conv2d, 19)

    class Final(torch.nn.Module):
        """Só a máscara final; o modelo também devolve as intermediárias."""

        def __init__(self, inner: torch.nn.Module) -> None:
            super().__init__()
            self.inner = inner

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            return self.inner(x)[-1]

    with torch.no_grad():
        torch.onnx.export(
            Final(net),
            torch.randn(1, 3, args.size, args.size),
            str(output),
            opset_version=19,
            input_names=["input_image"],
            output_names=["output_image"],
        )
    print(output, output.stat().st_size)


if __name__ == "__main__":
    main()
