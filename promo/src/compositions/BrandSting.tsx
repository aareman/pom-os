import React from 'react';
import {
  AbsoluteFill,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import {Backdrop, BrandLockup} from '../components';
import {brand, colors, fonts} from '../theme';

/**
 * 6-second reusable brand sting: pomegranate mark settles, wordmark follows,
 * tagline and "Powered by Fedora" resolve. Used as intro/outro everywhere.
 */
export const BrandSting: React.FC = () => {
  const frame = useCurrentFrame();
  const {fps, height} = useVideoConfig();

  const markIn = spring({frame, fps, config: {damping: 18, stiffness: 90}});
  const wordmark = interpolate(frame, [14, 36], [0, 1], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const wipe = interpolate(frame, [32, 58], [0, 1], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const tail = interpolate(frame, [52, 80], [0, 1], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });
  const fadeOut = interpolate(frame, [158, 179], [1, 0], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });

  return (
    <AbsoluteFill style={{opacity: fadeOut}}>
      <Backdrop tone="light" />
      <AbsoluteFill
        style={{
          alignItems: 'center',
          justifyContent: 'center',
          gap: height * 0.035,
        }}
      >
        <BrandLockup progress={markIn} wordmarkProgress={wordmark} heightRatio={0.42} />
        <div
          style={{
            width: `${wipe * 34}%`,
            height: 3,
            borderRadius: 2,
            background: `linear-gradient(90deg, ${colors.ruby}, ${colors.rubyBright})`,
          }}
        />
        <div
          style={{
            fontFamily: fonts.body,
            fontSize: height * 0.028,
            letterSpacing: '0.04em',
            color: colors.plum,
            opacity: tail * 0.85,
            transform: `translateY(${(1 - tail) * 14}px)`,
            maxWidth: '68%',
            textAlign: 'center',
          }}
        >
          {brand.tagline}
        </div>
      </AbsoluteFill>
    </AbsoluteFill>
  );
};
