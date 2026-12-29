import { Composition } from 'remotion';
import { Animation, AnimationProps } from './Animation';
import { Reel, Props } from './Reel';

const metadata = ({ props }: { props: Props | AnimationProps }) => ({
  durationInFrames: props.total, fps: props.fps, width: props.width, height: props.height,
});

export const Root = () => (
  <>
    <Composition id="Reel" component={Reel} defaultProps={{} as Props} calculateMetadata={metadata} />
    <Composition id="Animation" component={Animation} defaultProps={{} as AnimationProps} calculateMetadata={metadata} />
  </>
);
