import os, sys
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CD=os.path.join(ROOT,'server','tts','CosyVoice')
sys.path.insert(0,CD); sys.path.insert(0,os.path.join(CD,'third_party','Matcha-TTS'))
import torch, torchaudio
from cosyvoice.cli.cosyvoice import AutoModel
m=AutoModel(model_dir=os.path.join(ROOT,'models','Fun-CosyVoice3-0.5B-2512'))
m.add_zero_shot_spk('You are a helpful assistant.<|endofprompt|>只要能度过寒冬，种子就会发芽。', os.path.join(ROOT,'server','tts','voice_odette','prompt.wav'),'odette')
texts=['Facebook内存无法完全存储一台机器']*3
for i,t in enumerate(texts):
    chunks=[]
    for r in m.inference_zero_shot(t,'','',zero_shot_spk_id='odette',stream=False):
        a=r['tts_speech'].detach().cpu().float()
        if a.dim()==2: a=a.mean(dim=0) if a.shape[0]<a.shape[1] else a.mean(dim=1)
        chunks.append(a.flatten())
    raw=torch.cat(chunks)
    p=os.path.join(ROOT,'server','tts',f'burst_{i}.wav')
    torchaudio.save(p,raw.unsqueeze(0),m.sample_rate)
    print(i,round(raw.numel()/m.sample_rate,2),'s peak',round(float(raw.abs().max()),3),p)
