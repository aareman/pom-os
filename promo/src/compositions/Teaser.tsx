import React from 'react';
import {AbsoluteFill, Sequence, useVideoConfig} from 'remotion';
import {
  Backdrop,
  Body,
  EndCard,
  FeatureChip,
  FootageSlot,
  FootageSplit,
  Heading,
  Kicker,
  Reveal,
  Scene,
} from '../components';
import {colors, fonts} from '../theme';

/**
 * 27-second teaser. Three beats: hook, product flashes, promise + end card.
 * Screen footage is represented by slots until clean captures exist.
 */
export const Teaser: React.FC<{portrait?: boolean}> = ({portrait = false}) => {
  const {height} = useVideoConfig();

  return (
    <AbsoluteFill>
      {/* 0–4.5s: hook */}
      <Sequence from={0} durationInFrames={135}>
        <Backdrop tone="dark" />
        <Scene tone="dark">
          <Reveal delay={4}>
            <Kicker tone="dark">Version 1</Kicker>
          </Reveal>
          <Reveal delay={10}>
            <Heading tone="dark" align="center" maxWidth={portrait ? '95%' : '78%'}>
              A computer that follows
              {portrait ? ' ' : <br />}
              your house rules.
            </Heading>
          </Reveal>
          <Reveal delay={26}>
            <Body tone="dark" align="center">
              Filtering, time limits, apps, and a desktop for each person.
            </Body>
          </Reveal>
        </Scene>
      </Sequence>

      {/* 4.5–18.5s: proof flashes */}
      <Sequence from={135} durationInFrames={210}>
        <Backdrop tone="light" />
        <Scene>
          <FootageSplit
            footageDelay={2}
            textDelay={14}
            footage={<FootageSlot label="Filtering" note="Real UI capture slot" />}
          >
            <FeatureChip index="1" title="Filtering that reads the page" detail="Pictures, language and video judged on the machine." />
          </FootageSplit>
        </Scene>
      </Sequence>

      <Sequence from={345} durationInFrames={210}>
        <Backdrop tone="light" />
        <Scene>
          <FootageSplit
            footageSide="right"
            footageDelay={2}
            textDelay={14}
            footage={<FootageSlot label="Time limits" note="Real UI capture slot" />}
          >
            <FeatureChip index="2" title="Time limits that mean it" detail="A daily allowance and a weekly schedule per person." />
          </FootageSplit>
        </Scene>
      </Sequence>

      {/* 18.5–22s: parent admin */}
      <Sequence from={555} durationInFrames={105}>
        <Backdrop tone="dark" />
        <Scene tone="dark">
          <Reveal delay={2}>
            <Kicker tone="dark">One parent in charge</Kicker>
          </Reveal>
          <Reveal delay={10}>
            <Heading tone="dark" align="center" maxWidth={portrait ? '95%' : '80%'}>
              Everyone gets their own settings.
            </Heading>
          </Reveal>
          <Reveal delay={20}>
            <Body tone="dark" align="center">
              Groups, requests, protection and activity — in plain words.
            </Body>
          </Reveal>
        </Scene>
      </Sequence>

      {/* 22–27s: end card */}
      <Sequence from={660} durationInFrames={150}>
        <Backdrop tone="light" />
        <EndCard cta="Version 1 is coming" />
      </Sequence>

      <AbsoluteFill
        style={{
          pointerEvents: 'none',
          fontFamily: fonts.body,
          fontSize: height * 0.016,
          color: colors.plum,
          opacity: 0.45,
          alignItems: 'flex-end',
          justifyContent: 'flex-end',
          padding: height * 0.02,
        }}
      >
        POM OS · teaser animatic
      </AbsoluteFill>
    </AbsoluteFill>
  );
};
