const express = require('express');
const service = require('../services/corridorService');

const router = express.Router();

router.get('/api/corridors', (req, res) => res.json(service.list()));
router.get('/api/corridors/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/corridors/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
