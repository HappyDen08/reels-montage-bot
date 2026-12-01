import { Composition } from 'remotion';
import { Reel, Props } from './Reel';

export const Root = () => (
  <Composition
    id="Reel"
    component={Reel}
    defaultProps={{} as Props}
    calculateMetadata={({ props }) => ({
      durationInFrames: props.total, fps: props.fps, width: props.width, height: props.height,
    })}
  />
);
