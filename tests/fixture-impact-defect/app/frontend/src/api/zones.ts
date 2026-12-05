import { gql } from '@apollo/client';

export const GET_ZONES = gql`
  query GetZones { zones { id name speed } }
`;

export const SAVE_ZONE = gql`
  mutation SaveZone($input: ZoneInput!) { saveZone(input: $input) { id name speed } }
`;
