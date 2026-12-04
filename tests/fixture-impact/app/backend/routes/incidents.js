const express = require('express');
const service = require('../services/incidentService');

const router = express.Router();

router.get('/api/incidents', (req, res) => res.json(service.list()));
router.get('/api/incidents/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/incidents/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
