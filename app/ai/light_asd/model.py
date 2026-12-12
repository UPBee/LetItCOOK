# Light-ASD (Liao et al., CVPR 2023, MIT) - doar inferenta, fuzionat din model/Model.py + loss.py (lossAV.FC)
import torch
import torch.nn as nn

from .Classifier import BGRU
from .Encoder import visual_encoder, audio_encoder


class ASD_Model(nn.Module):
    def __init__(self):
        super().__init__()
        self.visualEncoder = visual_encoder()
        self.audioEncoder = audio_encoder()
        self.GRU = BGRU(128)

    def forward_visual_frontend(self, x):
        B, T, W, H = x.shape
        x = x.view(B, 1, T, W, H)
        x = (x / 255 - 0.4161) / 0.1688
        return self.visualEncoder(x)

    def forward_audio_frontend(self, x):
        x = x.unsqueeze(1).transpose(2, 3)
        return self.audioEncoder(x)

    def forward_audio_visual_backend(self, x1, x2):
        x = self.GRU(x1 + x2)
        return torch.reshape(x, (-1, 128))


class LossAV(nn.Module):
    # doar capul FC (cheile din checkpoint: lossAV.FC.*)
    def __init__(self):
        super().__init__()
        self.FC = nn.Linear(128, 2)


class LightASD(nn.Module):
    # numele atributelor = prefixele din checkpoint ("model.*", "lossAV.FC.*")
    def __init__(self):
        super().__init__()
        self.model = ASD_Model()
        self.lossAV = LossAV()

    @torch.no_grad()
    def logits(self, mfcc, faces):
        # mfcc (1, 4T, 13) float, faces (1, T, 112, 112) float 0..255 -> (T,) logit clasa "vorbeste"
        a = self.model.forward_audio_frontend(mfcc)
        v = self.model.forward_visual_frontend(faces)
        out = self.model.forward_audio_visual_backend(a, v)
        return self.lossAV.FC(out)[:, 1]
