import React, { useMemo } from 'react';
import {
  AbsoluteFill, Audio, Easing, Img, Sequence, interpolate, interpolateColors, random, spring,
  useCurrentFrame, useVideoConfig,
} from 'remotion';
import { Video } from '@remotion/media';

type Item = { src: string; kind: 'photo' | 'clip'; width: number; height: number; seconds: number };
type Fit = 'cover' | 'contain' | 'fill';
// src and audio are paths under the media server's root, which the render server puts in media
export type AnimationProps = {
  fps: number; width: number; height: number; total: number; audio: string; audioStart: number;
  items: Item[]; code: string; media: string;
};

// what the model's code may use, by the names it knows them; data/prompts/animation_system.txt describes them
const toolkit = (items: Item[], media: string, fps: number) => {
  const find = (item: number, kind: Item['kind']) => {
    const found = items[item - 1];
    if (found?.kind !== kind) throw new Error(`item ${item} is not a ${kind}`);
    return `${media}/${found.src}`;
  };
  const Photo: React.FC<{ item: number; fit?: Fit; style?: React.CSSProperties }> = ({ item, fit = 'cover', style }) => (
    <Img src={find(item, 'photo')} style={{ display: 'block', width: '100%', height: '100%', objectFit: fit, ...style }} />
  );
  const Clip: React.FC<{ item: number; start?: number; speed?: number; fit?: Fit; style?: React.CSSProperties }> = (
    { item, start = 0, speed = 1, fit = 'cover', style },
  ) => (
    <Video
      src={find(item, 'clip')} muted disallowFallbackToOffthreadVideo trimBefore={Math.round(start * fps)}
      playbackRate={speed} objectFit={fit} style={{ display: 'block', width: '100%', height: '100%', ...style }}
    />
  );
  return {
    React, h: React.createElement, Fragment: React.Fragment, AbsoluteFill, Sequence, Easing, interpolate,
    interpolateColors, random, spring, useCurrentFrame, useVideoConfig, Photo, Clip,
    items: items.map(({ kind, width, height, seconds }) => ({ kind, width, height, seconds })),
  };
};

// a Reel drawn by the model's own code, to repeat an example whose editing the fixed effects of Reel.tsx cannot make
export const Animation: React.FC<AnimationProps> = ({ code, items, media, audio, audioStart, total }) => {
  const { fps } = useVideoConfig();
  const Scene = useMemo(() => {
    const tools = toolkit(items, media, fps);
    // the block lets the code declare a name that the toolkit also has
    const scene = new Function(...Object.keys(tools), `"use strict"; {${code}\n}`)(...Object.values(tools));
    if (typeof scene !== 'function') throw new Error('the code must end with: return Scene;');
    return scene as React.FC;
  }, [code, items, media, fps]);
  return (
    <AbsoluteFill style={{ background: 'black', overflow: 'hidden' }}>
      <Scene />
      <Audio
        src={`${media}/${audio}`} trimBefore={Math.round(audioStart * fps)}
        volume={(f) => interpolate(f, [total - fps, total], [1, 0], { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' })}
      />
    </AbsoluteFill>
  );
};
