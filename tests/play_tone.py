# -*- coding: utf-8 -*-
"""Играть тон 440 Гц на устройстве вывода WASAPI, которое записывает Meeting Hub."""
import sys

import numpy as np
import pyaudiowpatch as pyaudio


def main():
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    with pyaudio.PyAudio() as audio:
        wasapi = audio.get_host_api_info_by_type(pyaudio.paWASAPI)
        device = audio.get_device_info_by_index(wasapi["defaultOutputDevice"])
        rate = int(device["defaultSampleRate"])
        channels = int(device["maxOutputChannels"])
        tone = (0.3 * np.sin(2 * np.pi * 440 * np.arange(rate) / rate)).astype(np.float32)
        frames = np.repeat(tone[:, None], channels, axis=1).tobytes()
        print(f"Playing 440 Hz via WASAPI: {device['name']} ({rate} Hz, {channels} channels)", flush=True)
        with audio.open(format=pyaudio.paFloat32, channels=channels, rate=rate,
                        output=True, output_device_index=device["index"]) as stream:
            for _ in range(seconds):
                stream.write(frames)


if __name__ == "__main__":
    main()
