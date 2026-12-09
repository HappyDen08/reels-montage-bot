import React from 'react';
import {
  AbsoluteFill, Audio, Img, Sequence, continueRender, delayRender, interpolate, spring,
  staticFile, useCurrentFrame, useVideoConfig,
} from 'remotion';
import { loadFont } from '@remotion/fonts';
import { Video } from '@remotion/media';

type View = { zoom: number; x: number; y: number; angle: number };
type Framing = View & { to: View };
type Dir = 'left' | 'right' | 'up' | 'down';
type Shot = {
  src: string; from: number; frames: number; kind: 'photo' | 'clip'; transition: string; tframes: number;
  hit: number; frame: Framing; fit: 'fill' | 'fit'; look: string; direction: Dir | null; size: [number, number];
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

const BASES = ['none', 'cut', 'fade', 'slide', 'wipe', 'reveal', 'flash', 'blur', 'zoom', 'circle', 'whip', 'flip', 'split', 'slider', 'dip', 'spin'];
// warm and cool tint through a soft-light layer: CSS filters have no colour temperature
const LOOKS: Record<string, { filter?: string; tint?: string }> = {
  none: {},
  bw: { filter: 'grayscale(1) contrast(1.1)' },
  contrast: { filter: 'contrast(1.3) saturate(1.15)' },
  warm: { tint: 'rgba(255,150,50,0.35)' },
  cool: { tint: 'rgba(60,140,255,0.35)' },
  faded: { filter: 'contrast(0.82) brightness(1.08) saturate(0.75)' },
};
const clamp01 = (v: number) => Math.min(1, Math.max(0, v));
const ease = (p: number) => (p < 0.5 ? 4 * p ** 3 : 1 - (-2 * p + 2) ** 3 / 2);
const smooth = (p: number) => p * p * (3 - 2 * p);
const peak = (p: number, hit: number) => clamp01(p < hit ? p / hit : (1 - p) / (1 - hit));
const baseOf = (effect: string) => effect.split('+').find((part) => BASES.includes(part)) ?? 'cut';
const overlaysOf = (effect: string) => effect.split('+').filter((part) => !BASES.includes(part));
// how much a W x H picture turned by deg must grow to still cover the W x H screen
const coverTurn = (deg: number, W: number, H: number) => {
  const a = (Math.abs(deg) * Math.PI) / 180;
  return Math.cos(a) + (Math.max(W, H) / Math.min(W, H)) * Math.sin(a);
};
// the corner a diagonal wipe or split starts from, as mirrorings of the top-left one
const CORNER: Record<Dir, [boolean, boolean]> = { right: [false, false], left: [true, true], down: [true, false], up: [false, true] };

const Picture: React.FC<{ shot: Shot; s: number; style?: React.CSSProperties }> = ({ shot, s, style }) => {
  const { width: W, height: H } = useVideoConfig();
  const [w, h] = shot.size;
  const box: React.CSSProperties = { position: 'absolute', width: w * s, height: h * s, left: (W - w * s) / 2, top: (H - h * s) / 2, ...style };
  // a clip shot is a piece cut to exactly this shot, so it plays from its start; Video decodes it in the
  // browser: OffthreadVideo lost frames of clips ("No frame found") and must not be fallen back to
  return shot.kind === 'photo'
    ? <Img src={shot.src} style={box} />
    : <Video src={shot.src} muted disallowFallbackToOffthreadVideo objectFit="fill" style={box} />;
};

const Content: React.FC<{ shot: Shot }> = ({ shot }) => {
  const f = useCurrentFrame();
  const { width: W, height: H } = useVideoConfig();
  const [w, h] = shot.size;
  const cover = Math.max(W / w, H / h);
  const s0 = shot.fit === 'fit' ? Math.min(W / w, H / h) : cover;
  const fr = shot.frame;
  const k = smooth(clamp01(f / Math.max(shot.frames - 1, 1)));
  const mix = (a: number, b: number) => a + (b - a) * k;
  const z = mix(fr.zoom, fr.to.zoom);
  const angle = mix(fr.angle, fr.to.angle);
  // the framing point is given on the whole picture; move it onto the screen and keep the view inside it
  const cx = mix(fr.x, fr.to.x) * w * s0 - (w * s0 - W) / 2;
  const cy = mix(fr.y, fr.to.y) * h * s0 - (h * s0 - H) / 2;
  const vx = Math.min(Math.max(cx, W / (2 * z)), W - W / (2 * z));
  const vy = Math.min(Math.max(cy, H / (2 * z)), H - H / (2 * z));
  const look = LOOKS[shot.look] ?? LOOKS.none;
  return (
    <AbsoluteFill style={{ overflow: 'hidden', filter: look.filter }}>
      <AbsoluteFill style={{ transform: angle ? `rotate(${angle}deg) scale(${coverTurn(angle, W, H)})` : undefined }}>
        <AbsoluteFill style={{ transformOrigin: '0 0', transform: `translate(${W / 2 - vx * z}px, ${H / 2 - vy * z}px) scale(${z})` }}>
          {shot.fit === 'fit' && <Picture shot={shot} s={cover} style={{ filter: 'blur(40px) brightness(0.7)', transform: 'scale(1.15)' }} />}
          <Picture shot={shot} s={s0} />
        </AbsoluteFill>
      </AbsoluteFill>
      {look.tint && <AbsoluteFill style={{ background: look.tint, mixBlendMode: 'soft-light' }} />}
    </AbsoluteFill>
  );
};

// a line sweeping across the screen in dir, pos of the way: what of the next shot it shows, and where it is
const sweep = (pos: number, dir: Dir, W: number, H: number) => {
  const q = 100 - 100 * pos;
  const clip = { right: `inset(0 ${q}% 0 0)`, left: `inset(0 0 0 ${q}%)`, down: `inset(0 0 ${q}% 0)`, up: `inset(${q}% 0 0 0)` }[dir];
  const vertical = dir === 'left' || dir === 'right';
  const at = (dir === 'right' || dir === 'down' ? pos : 1 - pos) * (vertical ? W : H);
  return { clip, at, vertical };
};

const Line: React.FC<{ at: number; vertical: boolean }> = ({ at, vertical }) => (
  <div style={{
    position: 'absolute', background: 'white', boxShadow: '0 0 24px rgba(0,0,0,0.45)',
    ...(vertical ? { top: 0, bottom: 0, left: at - 3, width: 6 } : { left: 0, right: 0, top: at - 3, height: 6 }),
  }} />
);

// how a shot looks while it enters (p of its own transition) and leaves (p of the next shot's transition)
const ShotLayer: React.FC<{ shot: Shot; next?: Shot; index: number }> = ({ shot, next, index }) => {
  const f = useCurrentFrame();
  const { width: W, height: H } = useVideoConfig();
  const content = <Content shot={shot} />;
  const transforms: string[] = [];
  const filters: string[] = [];
  const style: React.CSSProperties = {};
  const over: React.ReactNode[] = [];
  let ghost: React.ReactNode = null;
  let whip = 0;
  let whipVertical = false;

  if (shot.transition !== 'none' && f < shot.tframes) {
    const p = f / shot.tframes;
    const e = ease(p);
    const dir = shot.direction ?? 'left';
    const [dx, dy] = { left: [-1, 0], right: [1, 0], up: [0, -1], down: [0, 1] }[dir];
    const [fx, fy] = CORNER[dir];
    const pt = (x: number, y: number) => `${fx ? 100 - x : x}% ${fy ? 100 - y : y}%`;
    switch (baseOf(shot.transition)) {
      case 'cut': style.opacity = p >= shot.hit ? 1 : 0; break;
      case 'fade': style.opacity = e; break;
      case 'slide': transforms.push(`translate(${-dx * (1 - e) * W}px, ${-dy * (1 - e) * H}px)`); break;
      case 'whip':
        transforms.push(`translate(${-dx * (1 - e) * W}px, ${-dy * (1 - e) * H}px)`);
        whip = peak(p, 0.5);
        whipVertical = dy !== 0;
        break;
      case 'wipe': style.clipPath = `polygon(${pt(0, 0)}, ${pt(200 * e, 0)}, ${pt(0, 200 * e)})`; break;
      case 'reveal': {
        const s = sweep(e, dir, W, H);
        style.clipPath = s.clip;
        over.push(<Line key="l" at={s.at} vertical={s.vertical} />);
        break;
      }
      case 'flash':
        style.opacity = p >= 0.5 ? 1 : 0;
        over.push(<AbsoluteFill key="w" style={{ background: 'white', opacity: peak(p, 0.5) }} />);
        break;
      case 'dip': style.opacity = clamp01((p - 0.5) * 2); break;
      case 'blur': style.opacity = e; filters.push(`blur(${(1 - e) * 28}px)`); break;
      case 'zoom': style.opacity = e; transforms.push(`scale(${1.3 - 0.3 * e})`); break;
      case 'circle': style.clipPath = `circle(${e * Math.hypot(W, H) / 2}px at 50% 50%)`; break;
      case 'flip':
        if (p < 0.5) style.opacity = 0;
        else transforms.push(`perspective(2400px) rotate${dx ? 'Y' : 'X'}(${(dx || dy) * 90 * (1 - ease((p - 0.5) * 2))}deg)`);
        break;
      case 'spin': {
        const turn = (dx || dy) * -90 * (1 - ease(clamp01((p - 0.5) * 2)));
        if (p < 0.5) style.opacity = 0;
        else transforms.push(`rotate(${turn}deg) scale(${coverTurn(turn, W, H)})`);
        filters.push(`blur(${peak(p, 0.5) * 12}px)`);
        break;
      }
      case 'split': {
        const k = ease(clamp01(p / 0.15));
        const d = clamp01((p - 0.7) / 0.3);
        style.clipPath = `polygon(${pt(0, 0)}, ${pt(100 * k, 0)}, ${pt(0, 100 * k)})`;
        ghost = <AbsoluteFill style={{ opacity: ease(d) }}>{content}</AbsoluteFill>;
        over.push(
          <svg key="s" width={W} height={H} style={{ position: 'absolute', opacity: 1 - d }}>
            <line
              x1={fx ? W - k * W : k * W} y1={fy ? H : 0} x2={fx ? W : 0} y2={fy ? H - k * H : k * H}
              stroke="white" strokeWidth={6}
            />
          </svg>,
        );
        break;
      }
      case 'slider': {
        const pos = p < 0.2 ? ease(p / 0.2) * 0.5 : p < 0.7 ? 0.5 : 0.5 + ease((p - 0.7) / 0.3) * 0.52;
        const s = sweep(pos, dir, W, H);
        style.clipPath = s.clip;
        over.push(<Line key="l" at={s.at} vertical={s.vertical} />);
        over.push(
          <div key="h" style={{
            position: 'absolute', left: (s.vertical ? s.at : W / 2) - 40, top: (s.vertical ? H / 2 : s.at) - 40,
            width: 80, height: 80, borderRadius: 40, background: 'white', boxShadow: '0 4px 24px rgba(0,0,0,0.35)',
            display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: FONT, fontSize: 36, color: '#222',
            transform: s.vertical ? undefined : 'rotate(90deg)',
          }}>‹ ›</div>,
        );
        break;
      }
    }
  }
  if (next && next.transition !== 'none' && f >= shot.frames - next.tframes) {
    const p = (f - (shot.frames - next.tframes)) / next.tframes;
    const e = ease(p);
    const [dx, dy] = { left: [-1, 0], right: [1, 0], up: [0, -1], down: [0, 1] }[next.direction ?? 'left'];
    switch (baseOf(next.transition)) {
      case 'slide': transforms.push(`translate(${dx * e * W}px, ${dy * e * H}px)`); break;
      case 'whip':
        transforms.push(`translate(${dx * e * W}px, ${dy * e * H}px)`);
        whip = peak(p, 0.5);
        whipVertical = dy !== 0;
        break;
      case 'zoom': transforms.push(`scale(${1 + 0.5 * e})`); filters.push(`blur(${e * 10}px)`); break;
      case 'blur': filters.push(`blur(${e * 28}px)`); break;
      case 'dip': style.opacity = 1 - clamp01(p * 2); break;
      case 'flip':
        if (p >= 0.5) style.opacity = 0;
        else transforms.push(`perspective(2400px) rotate${dx ? 'Y' : 'X'}(${-(dx || dy) * 90 * ease(p * 2)}deg)`);
        break;
      case 'spin': {
        const turn = (dx || dy) * 90 * ease(clamp01(p * 2));
        if (p >= 0.5) style.opacity = 0;
        else transforms.push(`rotate(${turn}deg) scale(${coverTurn(turn, W, H)})`);
        filters.push(`blur(${peak(p, 0.5) * 12}px)`);
        break;
      }
    }
  }
  if (whip) filters.push(`url(#whip-${index})`);
  return (
    <AbsoluteFill>
      <svg width={0} height={0} style={{ position: 'absolute' }}>
        <filter id={`whip-${index}`} x={whipVertical ? '0' : '-10%'} y={whipVertical ? '-10%' : '0'} width={whipVertical ? '100%' : '120%'} height={whipVertical ? '120%' : '100%'}>
          <feGaussianBlur stdDeviation={whipVertical ? `0 ${whip * 60}` : `${whip * 60} 0`} />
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
  if (overlays.includes('rgb') && k > 0) filters.push('url(#rgb)');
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
        <filter id="rgb" x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
          <feColorMatrix in="SourceGraphic" values="1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 1 0" result="r0" />
          <feOffset in="r0" dx={shift} result="r" />
          <feColorMatrix in="SourceGraphic" values="0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 1 0" result="g" />
          <feColorMatrix in="SourceGraphic" values="0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 1 0" result="b0" />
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
      {overlays.includes('flash') && <AbsoluteFill style={{ background: 'white', opacity: k * 0.85 }} />}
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
