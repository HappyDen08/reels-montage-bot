import React from 'react';
import {
  AbsoluteFill, Audio, Img, Sequence, continueRender, delayRender, interpolate, spring,
  staticFile, useCurrentFrame, useVideoConfig,
} from 'remotion';
import { loadFont } from '@remotion/fonts';
import { Video } from '@remotion/media';

type Framing = { zoom: number; x: number; y: number; move: 'hold' | 'in' | 'out' };
type Shot = {
  src: string; from: number; frames: number; kind: 'photo' | 'clip'; transition: string; tframes: number;
  hit: number; frame: Framing | null; size?: [number, number];
};
type Text = { text: string; start: number; end: number; position: 'top' | 'middle' | 'bottom'; size: 'small' | 'medium' | 'large' };
// src and audio are paths under the media server's root, which the render server puts in media
export type Props = {
  fps: number; width: number; height: number; total: number; audio: string; audioStart: number;
  texts: Text[]; shots: Shot[]; media: string;
};

const FONT = 'Montserrat';
const fontLoaded = delayRender('font');
loadFont({ family: FONT, url: staticFile('Montserrat-Bold.ttf'), weight: '700' }).then(() => continueRender(fontLoaded));

const BASES = ['none', 'cut', 'fade', 'slide', 'wipe', 'reveal', 'flash', 'blur', 'zoom', 'circle', 'whip', 'flip', 'split', 'slider'];
const clamp01 = (v: number) => Math.min(1, Math.max(0, v));
const ease = (p: number) => (p < 0.5 ? 4 * p ** 3 : 1 - (-2 * p + 2) ** 3 / 2);
const smooth = (p: number) => p * p * (3 - 2 * p);
const peak = (p: number, hit: number) => clamp01(p < hit ? p / hit : (1 - p) / (1 - hit));
const baseOf = (effect: string) => effect.split('+').find((part) => BASES.includes(part)) ?? 'cut';
const overlaysOf = (effect: string) => effect.split('+').filter((part) => !BASES.includes(part));

const Photo: React.FC<{ shot: Shot }> = ({ shot }) => {
  const f = useCurrentFrame();
  const { width: W, height: H } = useVideoConfig();
  const [w, h] = shot.size!;
  const s0 = Math.max(W / w, H / h);
  const fr = shot.frame ?? { zoom: 1, x: 0.5, y: 0.5, move: 'hold' };
  // a held photo still drifts in slightly: a perfectly still frame reads as a frozen video
  const [z0, z1] = fr.move === 'in' ? [1, fr.zoom] : fr.move === 'out' ? [fr.zoom, 1] : [fr.zoom, fr.zoom * 1.04];
  const z = z0 + (z1 - z0) * smooth(clamp01(f / Math.max(shot.frames - 1, 1)));
  // the framing point is given on the whole photo; move it into the cover-cropped picture and keep the view inside it
  const cx = fr.x * w * s0 - (w * s0 - W) / 2;
  const cy = fr.y * h * s0 - (h * s0 - H) / 2;
  const vx = Math.min(Math.max(cx, W / (2 * z)), W - W / (2 * z));
  const vy = Math.min(Math.max(cy, H / (2 * z)), H - H / (2 * z));
  return (
    <AbsoluteFill style={{ overflow: 'hidden' }}>
      <AbsoluteFill style={{ transformOrigin: '0 0', transform: `translate(${W / 2 - vx * z}px, ${H / 2 - vy * z}px) scale(${z})` }}>
        <Img
          src={shot.src}
          style={{ position: 'absolute', width: w * s0, height: h * s0, left: (W - w * s0) / 2, top: (H - h * s0) / 2 }}
        />
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

// a clip shot is a piece cut to exactly this shot, so it plays from its start; Video decodes it in the
// browser: OffthreadVideo lost frames of clips ("No frame found") and must not be fallen back to
const Clip: React.FC<{ shot: Shot }> = ({ shot }) => {
  return (
    <AbsoluteFill style={{ overflow: 'hidden' }}>
      <Video
        src={shot.src} muted disallowFallbackToOffthreadVideo objectFit="cover"
        style={{ width: '100%', height: '100%', filter: 'blur(40px) brightness(0.7)', transform: 'scale(1.15)' }}
      />
      <AbsoluteFill>
        <Video src={shot.src} muted disallowFallbackToOffthreadVideo objectFit="contain" style={{ width: '100%', height: '100%' }} />
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

const Line: React.FC<{ x: number }> = ({ x }) => (
  <div style={{ position: 'absolute', top: 0, bottom: 0, left: x - 3, width: 6, background: 'white', boxShadow: '0 0 24px rgba(0,0,0,0.45)' }} />
);

// how a shot looks while it enters (p of its own transition) and leaves (p of the next shot's transition)
const ShotLayer: React.FC<{ shot: Shot; next?: Shot; index: number }> = ({ shot, next, index }) => {
  const f = useCurrentFrame();
  const { width: W, height: H } = useVideoConfig();
  const content = shot.kind === 'photo' ? <Photo shot={shot} /> : <Clip shot={shot} />;
  const transforms: string[] = [];
  const filters: string[] = [];
  const style: React.CSSProperties = {};
  const over: React.ReactNode[] = [];
  let ghost: React.ReactNode = null;
  let whip = 0;

  if (shot.transition !== 'none' && f < shot.tframes) {
    const p = f / shot.tframes;
    const e = ease(p);
    switch (baseOf(shot.transition)) {
      case 'cut': style.opacity = p >= shot.hit ? 1 : 0; break;
      case 'fade': style.opacity = e; break;
      case 'slide': transforms.push(`translateX(${(1 - e) * W}px)`); break;
      case 'whip': transforms.push(`translateX(${(1 - e) * W}px)`); whip = peak(p, 0.5); break;
      case 'wipe': style.clipPath = `polygon(0 0, ${200 * e}% 0, 0 ${200 * e}%)`; break;
      case 'reveal': style.clipPath = `inset(0 ${100 - 100 * e}% 0 0)`; over.push(<Line key="l" x={e * W} />); break;
      case 'flash':
        style.opacity = p >= 0.5 ? 1 : 0;
        over.push(<AbsoluteFill key="w" style={{ background: 'white', opacity: peak(p, 0.5) }} />);
        break;
      case 'blur': style.opacity = e; filters.push(`blur(${(1 - e) * 28}px)`); break;
      case 'zoom': style.opacity = e; transforms.push(`scale(${1.3 - 0.3 * e})`); break;
      case 'circle': style.clipPath = `circle(${e * Math.hypot(W, H) / 2}px at 50% 50%)`; break;
      case 'flip':
        if (p < 0.5) style.opacity = 0;
        else transforms.push(`perspective(2400px) rotateY(${-90 * (1 - ease((p - 0.5) * 2))}deg)`);
        break;
      case 'split': {
        const k = ease(clamp01(p / 0.15));
        const d = clamp01((p - 0.7) / 0.3);
        style.clipPath = `polygon(0 0, ${100 * k}% 0, 0 ${100 * k}%)`;
        ghost = <AbsoluteFill style={{ opacity: ease(d) }}>{content}</AbsoluteFill>;
        over.push(
          <svg key="s" width={W} height={H} style={{ position: 'absolute', opacity: 1 - d }}>
            <line x1={k * W} y1={0} x2={0} y2={k * H} stroke="white" strokeWidth={6} />
          </svg>,
        );
        break;
      }
      case 'slider': {
        const pos = p < 0.2 ? ease(p / 0.2) * 0.5 : p < 0.7 ? 0.5 : 0.5 + ease((p - 0.7) / 0.3) * 0.52;
        style.clipPath = `inset(0 ${100 - 100 * pos}% 0 0)`;
        over.push(<Line key="l" x={pos * W} />);
        over.push(
          <div key="h" style={{
            position: 'absolute', left: pos * W - 40, top: H / 2 - 40, width: 80, height: 80, borderRadius: 40,
            background: 'white', boxShadow: '0 4px 24px rgba(0,0,0,0.35)', display: 'flex', alignItems: 'center',
            justifyContent: 'center', fontFamily: FONT, fontSize: 36, color: '#222',
          }}>‹ ›</div>,
        );
        break;
      }
    }
  }
  if (next && next.transition !== 'none' && f >= shot.frames - next.tframes) {
    const p = (f - (shot.frames - next.tframes)) / next.tframes;
    const e = ease(p);
    switch (baseOf(next.transition)) {
      case 'slide': transforms.push(`translateX(${-e * W}px)`); break;
      case 'whip': transforms.push(`translateX(${-e * W}px)`); whip = peak(p, 0.5); break;
      case 'zoom': transforms.push(`scale(${1 + 0.5 * e})`); filters.push(`blur(${e * 10}px)`); break;
      case 'blur': filters.push(`blur(${e * 28}px)`); break;
      case 'flip':
        if (p >= 0.5) style.opacity = 0;
        else transforms.push(`perspective(2400px) rotateY(${90 * ease(p * 2)}deg)`);
        break;
    }
  }
  if (whip) filters.push(`url(#whip-${index})`);
  return (
    <AbsoluteFill>
      <svg width={0} height={0} style={{ position: 'absolute' }}>
        <filter id={`whip-${index}`} x="-10%" y="0" width="120%" height="100%">
          <feGaussianBlur stdDeviation={`${whip * 60} 0`} />
        </filter>
      </svg>
      {ghost}
      <AbsoluteFill style={{ ...style, transform: transforms.join(' ') || undefined, filter: filters.join(' ') || undefined }}>
        {content}
      </AbsoluteFill>
      {over}
    </AbsoluteFill>
  );
};

const TextLayer: React.FC<{ text: Text }> = ({ text }) => {
  const f = useCurrentFrame();
  const { width: W, height: H, fps } = useVideoConfig();
  const frames = Math.round((text.end - text.start) * fps);
  const pop = spring({ frame: f, fps, config: { damping: 14, stiffness: 180 } });
  const opacity = Math.min(clamp01(f / (0.15 * fps)), clamp01((frames - f) / (0.15 * fps)));
  const longest = Math.max(...text.text.split('\n').map((line) => line.length));
  const size = Math.min({ small: 0.055, medium: 0.075, large: 0.1 }[text.size] * W, (0.9 * W) / (0.7 * longest));
  const place: React.CSSProperties = text.position === 'top' ? { top: H * 0.14 }
    : text.position === 'bottom' ? { bottom: H * 0.2 } : { top: '50%', translate: '0 -50%' };
  return (
    <div style={{
      position: 'absolute', left: 0, right: 0, ...place, textAlign: 'center', whiteSpace: 'pre-line',
      fontFamily: FONT, fontWeight: 700, fontSize: size, lineHeight: 1.15, letterSpacing: '0.03em', color: 'white',
      textShadow: '0 4px 28px rgba(0,0,0,0.55), 0 0 3px rgba(0,0,0,0.7)', opacity,
      transform: `translateY(${(1 - pop) * 24}px) scale(${0.88 + 0.12 * pop})`,
    }}>{text.text}</div>
  );
};

// effects on top of the whole picture during a switch, strongest at its hit
const useStage = (shots: Shot[]) => {
  const frame = useCurrentFrame();
  const active = shots.find((s) => s.tframes && frame >= s.from && frame < s.from + s.tframes);
  if (!active) return { k: 0, overlays: [] as string[], p: 0 };
  const p = (frame - active.from) / active.tframes;
  return { k: peak(p, active.hit), overlays: overlaysOf(active.transition), p };
};

export const Reel: React.FC<Props> = (props) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const shots = props.shots.map((shot) => ({ ...shot, src: `${props.media}/${shot.src}` }));
  const { k, overlays, p } = useStage(shots);
  const transforms: string[] = [];
  const filters: string[] = [];
  if (overlays.includes('shake')) {
    transforms.push(`translate(${k * 40 * Math.sin(frame * 2.37)}px, ${k * 70 * Math.cos(frame * 1.77)}px) scale(${1 + 0.08 * k})`);
  }
  if (overlays.includes('punch')) { transforms.push(`scale(${1 + 0.25 * k})`); filters.push(`blur(${k * 3}px)`); }
  if (overlays.includes('glitch') && k > 0) filters.push('url(#glitch)');
  const shift = k * 30;
  return (
    <AbsoluteFill style={{ background: 'black' }}>
      <svg width={0} height={0} style={{ position: 'absolute' }}>
        <filter id="glitch" x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
          <feTurbulence type="fractalNoise" baseFrequency="0.0001 0.035" numOctaves={1} seed={frame} result="noise" />
          <feComponentTransfer in="noise" result="bands">
            <feFuncG type="discrete" tableValues="0.5" />
          </feComponentTransfer>
          <feDisplacementMap in="SourceGraphic" in2="bands" scale={k * 160} xChannelSelector="R" yChannelSelector="G" result="torn" />
          <feColorMatrix in="torn" values="1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 1 0" result="r0" />
          <feOffset in="r0" dx={shift} result="r" />
          <feColorMatrix in="torn" values="0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 1 0" result="g" />
          <feColorMatrix in="torn" values="0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 1 0" result="b0" />
          <feOffset in="b0" dx={-shift} result="b" />
          <feComposite in="r" in2="g" operator="arithmetic" k2={1} k3={1} result="rg" />
          <feComposite in="rg" in2="b" operator="arithmetic" k2={1} k3={1} />
        </filter>
      </svg>
      <AbsoluteFill style={{ transform: transforms.join(' ') || undefined, filter: filters.join(' ') || undefined }}>
        {shots.map((shot, i) => (
          <Sequence key={i} from={shot.from} durationInFrames={shot.frames}>
            <ShotLayer shot={shot} next={shots[i + 1]} index={i} />
          </Sequence>
        ))}
      </AbsoluteFill>
      {overlays.includes('leak') && (
        <AbsoluteFill style={{
          mixBlendMode: 'screen', opacity: k,
          background: `radial-gradient(ellipse 45% 70% at ${(1.4 * p - 0.2) * 100}% 40%, rgba(255,170,60,0.95), rgba(255,120,40,0.35) 45%, transparent 75%)`,
        }} />
      )}
      {props.texts.map((text, i) => (
        <Sequence key={`t${i}`} from={Math.round(text.start * fps)} durationInFrames={Math.round((text.end - text.start) * fps)}>
          <TextLayer text={text} />
        </Sequence>
      ))}
      <Audio
        src={`${props.media}/${props.audio}`} trimBefore={Math.round(props.audioStart * fps)}
        volume={(f) => interpolate(f, [props.total - fps, props.total], [1, 0], { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' })}
      />
    </AbsoluteFill>
  );
};
