# SC2 Neuro API Integration
An integration of the [Neuro API](https://github.com/VedalAI/neuro-sdk) for StarCraft 2

In the [Mod](Mod) and [Maps](Maps) folders is a demo for the implementation of the Neuro API in the first Mission of the Wings of Liberty campaign

Works and tested with [Gary](https://github.com/Govorunb/gary)

Please DM me to report any issues and give feedback

## Getting started
Note: Only works on Windows

For an easy setup, [download and run the latest release](https://github.com/ArthurWiese/SC2-Neuro-API-Integration/releases/latest). Start the SC2 Neuro Integration and continue with step **4**. Otherwise, follow the next steps below:

1. Download or clone the repo
2. Install the required modules for Python ([requirements.txt](requirements.txt)) or create an environment with [environment.yml](environment.yml) (**Tested with Python 3.14.4, other versions may not work**)

If you want to use CUDA for TTS of Neuro's chat messages (Optional Setup step **2**) and your GPU supports it, install onnxruntime-gpu with
```
pip install onnxruntime-gpu[cuda,cudnn]
```
3. Start the integration terminal by simply starting **Start SC2 Neuro Integration.bat** or running **SC2_integration.py** with Python
***
4. Set the banks path in the integration terminal to <...\Documents\StarCraft II\Accounts\\...\\...\Banks> with
```
banks_path 
```
and set the websocket server URL from [Gary](https://github.com/Govorunb/gary) with
```
neuro_url <URL>
```
5. Start the Neuro integration in the integration terminal while Gary's server is running with
```
start
```

### Optional Setup
1. If you want to send your voice transcripts to Neuro, download [Handy](https://github.com/cjpais/Handy), set it up and set the transcript DB path to <...\AppData\Roaming\com.pais.handy\history.db> with
```
transcript_db_path 
```
2. If you want to have TTS for Neuro's chat messages, download a voice from [PiperHub](https://piperhub.org) and set the voice path to the .onnx file with
```
voice_path
```
You can configure the voice volume and voice speed with
```
voice_volume <0-1>
voice_speed <0.5-2.0>
```
3. (For the Neuro WoL Integration) If you want to send the dialog texts from the intermissions, cutscenes and mission introductions to Neuro as context, download [Tesseract](https://github.com/stweil/tesseract/wiki) and set the Tesseract executable path to     <...\Tesseract-OCR\tesseract.exe> with
```
tesseract_path
```

### Integration Demo
To play a demo of the integration in action, copy the [.SC2Mod folder](Mod) into the Mods folder in your StarCraft 2 installation:
```
...\StarCraft II\Mods\<Here .SC2Mod folder>
```
Copy the [.SC2Map folders](Maps) into the Maps\Campaign folder (maybe need to create the Campaign folder) in your StarCraft 2 installation:
```
...\StarCraft II\Maps\Campaign\<Here .SC2Map folders>
```
Start a new Wings of Liberty campaign in StarCraft 2 and start the first mission

Note: For custom text to be displayed correctly you need to have your game language switched to English

## Documentation
See the documentation to learn how to mod StarCraft 2 to work with the Neuro API: 

[SC2 Neuro API Integration Documentation](Documentation/Documentation.md)

## What I want to use this integration for
My goal is to create a custom Wings of Liberty campaign experience where Neuro gets context, triggers effects in the game and selects, gains and uses permanent abilities over the course of the campaign and navigates through intermissions herself:

[SC2 Neuro WoL Integration](https://github.com/ArthurWiese/SC2-Neuro-WoL-Integration)

For proposing ideas and current progress see [SC2 Neuro WoL Integration plan](https://docs.google.com/spreadsheets/d/1aMBb_p_7_Iz50ajwpbP28pfU4uuB_lrLls13Mwx0Uxs/edit?usp=sharing)

If you want to contribute to the SC2 Neuro WoL Integration, DM me and I will add you to the repo

## Licensing
- Original maps are owned by Blizzard®
- This repo contains original Blizzard® assets. These are part of the base game and licensed by their terms
- This repo contains code from from the StarCraft II Client - protocol by Blizzard®. See [License](License%20%28s2client-proto%29.txt). See [Repo](https://github.com/Blizzard/s2client-proto)
- This repo contains code form the StarCraft II API Client for Python 3 by BurnySc2. See [License](License%20%28python-sc2%29.txt). See [Repo](https://github.com/BurnySc2/python-sc2)
- Otherwise [License](LICENSE) applies

Blizzard, Wings of Liberty and StarCraft are registered trademarks of Blizzard Entertainment, Inc., in the U.S. and/or other countries
