import React from 'react';
import {Composition} from 'remotion';
import {Ad} from './Ad';
import {adSchema, FORMATS, type AdProps} from './schema';
import sample from './sample-props.json';

export const Root: React.FC = () => (
	<Composition
		id="Ad"
		component={Ad}
		schema={adSchema}
		defaultProps={sample as unknown as AdProps}
		fps={30}
		width={1080}
		height={1920}
		durationInFrames={450}
		calculateMetadata={({props}) => ({
			fps: props.fps,
			durationInFrames: Math.round(props.durationSec * props.fps),
			...FORMATS[props.format],
		})}
	/>
);
