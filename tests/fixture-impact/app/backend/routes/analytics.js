const express = require('express');
const { unusual } = require('../services/patternDetection');

const router = express.Router();

router.get('/api/analytics/volumes', (req, res) => res.json([]));
router.post('/api/analytics/unusual', (req, res) => res.json({ unusual: unusual(req.body.counts, req.body.usual) }));

module.exports = router;
